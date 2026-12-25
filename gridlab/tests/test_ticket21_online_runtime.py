from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import sqlite3
import threading
import time
import json

import pytest

from gridlab.api.canonical_translation import characterize_legacy_backtest
from gridlab.canonical._identity import content_identity
from gridlab.canonical.adaptation import AdaptationState, EvidenceQuality, PriorDecisionEvidence
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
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
    EngineeringPaperProfile,
    EngineeringPaperRunContext,
    FakeVenuePlan,
    IngressCapacityPolicy,
    IngressItemKind,
    PaperModeAdapter,
    RuntimeCrashBoundary,
    RuntimeIngressItem,
    RuntimePhase,
    RuntimeProjection,
    RuntimeSeed,
    SQLiteModeIsolatedRuntime,
    VenueOrderState,
    make_adaptation_ingress_item,
    make_market_data_ingress_item,
)
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.binance_public import (
    BinanceAggregateTradeObservationRecord,
    BinanceAggregateTradeReconciliationPolicy,
    BinanceDepthDerivedBBOObservationRecord,
    BinanceGenerationStarted,
    BinanceHttpResponse,
    BinancePublicMarketDataConfig,
    BinancePublicMarketDataConnector,
)
from gridlab.runtime.market_data import (
    BestBidOffer,
    DepthDerivedBBOObservation,
    DepthDiff,
    MarketAggregateTrade,
    MarketDataGeneration,
    MarketTrade,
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


def test_paper_boundary_guard_serializes_external_sqlite_writer(tmp_path) -> None:
    seed = replace(runtime_seed(), environment="ENGINEERING_PAPER")
    database = tmp_path / "paper-boundary-guard.db"
    runtime = SQLiteModeIsolatedRuntime(
        database,
        seed=seed,
        ingress_policy=ingress_policy(),
    )
    writer_started = threading.Event()
    writer_acquired = threading.Event()

    def writer() -> None:
        writer_started.set()
        with sqlite3.connect(database, timeout=1.0) as connection:
            connection.execute("BEGIN IMMEDIATE")
            writer_acquired.set()
            connection.rollback()

    thread = threading.Thread(target=writer, daemon=True)
    with runtime.operating_boundary_guard():
        thread.start()
        assert writer_started.wait(timeout=1.0)
        assert not writer_acquired.wait(timeout=0.05)

    assert writer_acquired.wait(timeout=1.0)
    thread.join(timeout=1.0)
    assert not thread.is_alive()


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
    confirmation_state: AdaptationState = AdaptationState.RANGE_HIGH_VOLATILITY,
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
                state=confirmation_state,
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


def market_trade_item(
    *,
    generation_identity: str = "sha256:market-data-generation",
    source_event_key: str = "trade-1",
    source_sequence: int = 1,
    continuity: str = "new",
    predecessor_identity: str | None = None,
    price: str = "100.00",
    generation: MarketDataGeneration | None = None,
) -> RuntimeIngressItem:
    event_time = DomainTime(BOUNDARY)
    received_time = DomainTime(BOUNDARY + timedelta(seconds=1))
    market_event = MarketTrade(
        schema_version="market-trade/v1",
        source_event_key=source_event_key,
        source_sequence=source_sequence,
        symbol="BTCEUR",
        trade_time=event_time,
        received_time=received_time,
        price=price,
        quantity="0.25",
        side="BUY",
    )
    event = CanonicalEvent.create(
        schema="binance-spot-trade/v1",
        source=EventSource(system="binance-public", stream="trade"),
        source_event_key=source_event_key,
        source_sequence=source_sequence,
        event_time=event_time,
        received_time=received_time,
        correlation_id=f"market:{source_event_key}",
        causation_id=None,
        payload={
            "e": "trade",
            "s": "BTCEUR",
            "t": source_sequence,
            "p": price,
            "q": "0.25",
            "m": False,
        },
    )
    generation = generation or MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://public.example/stream",
        subscriptions=("BTCEUR@trade",),
        source_identity=generation_identity,
        predecessor_identity=predecessor_identity,
        continuity=continuity,
        closure_reason=None,
        started_at=DomainTime(BOUNDARY - timedelta(seconds=5)),
        ended_at=None,
    )
    return make_market_data_ingress_item(
        event=event,
        market_event=market_event,
        generation=generation,
    )


def market_aggregate_trade_item(
    *,
    generation: MarketDataGeneration,
    source_event_key: str = "aggregate-trade-301",
    aggregate_id: int = 301,
    price: str = "100.00",
) -> RuntimeIngressItem:
    event_time = DomainTime(BOUNDARY)
    received_time = DomainTime(BOUNDARY + timedelta(seconds=1))
    source_payload = json.dumps(
        {
            "e": "aggTrade",
            "E": 1735804800100,
            "s": "BTCEUR",
            "a": aggregate_id,
            "f": 400,
            "l": 405,
            "p": price,
            "q": "0.25",
            "T": 1735804800000,
            "m": False,
            "M": True,
        },
        separators=(",", ":"),
    )
    market_event = MarketAggregateTrade(
        schema_version="market-aggregate-trade/v1",
        source_event_key=source_event_key,
        source_sequence=aggregate_id,
        symbol="BTCEUR",
        aggregate_id=aggregate_id,
        first_trade_id=400,
        last_trade_id=405,
        trade_time=event_time,
        received_time=received_time,
        price=price,
        quantity="0.25",
        buyer_is_maker=False,
        is_best_match=True,
    )
    event = CanonicalEvent.create(
        schema="binance-spot-aggregate-trade/v1",
        source=EventSource(system="binance-public", stream="aggTrade"),
        source_event_key=source_event_key,
        source_sequence=aggregate_id,
        event_time=event_time,
        received_time=received_time,
        correlation_id=f"market:{source_event_key}",
        causation_id=None,
        payload={
            "a": aggregate_id,
            "f": 400,
            "l": 405,
            "p": price,
            "q": "0.25",
            "T": 1735804800000,
            "m": False,
            "M": True,
            "source_payload": source_payload,
        },
    )
    return make_market_data_ingress_item(
        event=event,
        market_event=market_event,
        generation=generation,
    )


def depth_derived_bbo_item(
    *,
    generation: MarketDataGeneration,
    policy_identity: str = "sha256:market-data-policy",
) -> RuntimeIngressItem:
    event_time = DomainTime(BOUNDARY)
    received_time = DomainTime(BOUNDARY + timedelta(seconds=1))
    depth_generation_identity = f"sha256:{'d' * 64}"
    source_event_key = f"binance-depth-derived-bbo:BTCEUR:{depth_generation_identity}:1001"
    source_payload = json.dumps(
        {
            "e": "depthUpdate",
            "E": 1735804800000,
            "s": "BTCEUR",
            "U": 1000,
            "u": 1001,
            "b": [["99.99", "0.7"]],
            "a": [["100.01", "0.4"]],
        },
        separators=(",", ":"),
    )
    source_payload_identity = hashlib.sha256(source_payload.encode("utf-8")).hexdigest()
    market_event = DepthDerivedBBOObservation(
        schema_version="market-depth-derived-bbo/v1",
        source_event_key=source_event_key,
        source_sequence_scope=f"depth-derived:{depth_generation_identity}",
        source_sequence=1001,
        symbol="BTCEUR",
        depth_generation_identity=depth_generation_identity,
        transport_generation_identity=generation.source_identity,
        snapshot_identity=f"sha256:{'e' * 64}",
        snapshot_last_update_id=1000,
        snapshot_limit=2,
        first_update_id=1000,
        final_update_id=1001,
        event_time=event_time,
        received_time=received_time,
        bid_price="99.99",
        bid_quantity="0.7",
        ask_price="100.01",
        ask_quantity="0.4",
        bid_coverage_bound="99.90",
        ask_coverage_bound="100.10",
        coverage_status="WITHIN_INITIAL_SNAPSHOT",
        derivation_rule_version="binance-depth-derived-bbo/v1",
        source_payload_identity=source_payload_identity,
    )
    event = CanonicalEvent.create(
        schema="binance-spot-depth-derived-bbo/v1",
        source=EventSource(system="binance-public", stream="depth-derived-bbo"),
        source_event_key=source_event_key,
        source_sequence=1001,
        event_time=event_time,
        received_time=received_time,
        correlation_id=f"market:{source_event_key}",
        causation_id=None,
        payload={
            "market_data_policy_identity": policy_identity,
            "symbol": market_event.symbol,
            "depth_generation_identity": depth_generation_identity,
            "transport_generation_identity": generation.source_identity,
            "snapshot_identity": market_event.snapshot_identity,
            "snapshot_last_update_id": market_event.snapshot_last_update_id,
            "snapshot_limit": market_event.snapshot_limit,
            "first_update_id": market_event.first_update_id,
            "final_update_id": market_event.final_update_id,
            "bid_price": market_event.bid_price,
            "bid_quantity": market_event.bid_quantity,
            "ask_price": market_event.ask_price,
            "ask_quantity": market_event.ask_quantity,
            "bid_coverage_bound": market_event.bid_coverage_bound,
            "ask_coverage_bound": market_event.ask_coverage_bound,
            "coverage_status": market_event.coverage_status,
            "derivation_rule_version": market_event.derivation_rule_version,
            "source_event_time": market_event.event_time.identity_payload(),
            "source_received_time": market_event.received_time.identity_payload(),
            "source_payload": source_payload,
            "source_payload_sha256": source_payload_identity,
            "source_payload_identity": source_payload_identity,
        },
    )
    return make_market_data_ingress_item(
        event=event,
        market_event=market_event,
        generation=generation,
    )


def runtime(tmp_path, **policy_changes: object) -> SQLiteModeIsolatedRuntime:
    return SQLiteModeIsolatedRuntime(
        tmp_path / "ticket21-runtime.db",
        seed=runtime_seed(),
        ingress_policy=ingress_policy(**policy_changes),
    )


def engineering_profile(
    *,
    simulator_identity: str = "sha256:simulator",
    market_data_policy_identity: str = "sha256:market-data-policy",
) -> EngineeringPaperProfile:
    return EngineeringPaperProfile(
        strategy_configuration_identity="sha256:configuration",
        source_identity="sha256:source",
        build_identity="sha256:build",
        release_identity="sha256:release",
        simulator_identity=simulator_identity,
        market_data_policy_identity=market_data_policy_identity,
    )


def engineering_run_context(
    profile: EngineeringPaperProfile,
    run_id: str,
) -> EngineeringPaperRunContext:
    return EngineeringPaperRunContext(
        run_id=run_id,
        profile_identity=profile.profile_identity,
        strategy_configuration_identity=profile.strategy_configuration_identity,
        symbol="BTCEUR",
        base_asset="BTC",
        quote_asset="EUR",
        allocation_id=content_identity(
            "ticket108-runtime-allocation/v1",
            {"run_id": run_id},
        ),
        allocation_source_identity=content_identity(
            "ticket108-runtime-allocation-source/v1",
            {"run_id": run_id},
        ),
        base_allocation_commitment=exact("0.60000000", "base_quantity"),
        quote_allocation_commitment=exact("250"),
        initial_base_holdings=exact("0.60000000", "base_quantity"),
        initial_quote_holdings=exact("200"),
    )


def test_runtime_requires_policy_and_run_bound_generation_identities(tmp_path) -> None:
    profile = engineering_profile(market_data_policy_identity="sha256:bound-policy")
    generation_identity = "bound-generation"
    isolated = SQLiteModeIsolatedRuntime(
        tmp_path / "market-data-identity-runtime.db",
        seed=runtime_seed(),
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        market_data_generation_identity=generation_identity,
    )

    isolated.require_market_data_identity(
        policy_identity=profile.market_data_policy_identity,
    )
    with pytest.raises(ValueError, match="policy identity"):
        isolated.require_market_data_identity(policy_identity="sha256:other-policy")
    with pytest.raises(ValueError, match="generation identity"):
        isolated.require_market_data_identity(
            policy_identity=profile.market_data_policy_identity,
            generation_identity="other-generation",
        )

    unprofiled = runtime(tmp_path / "unprofiled")
    with pytest.raises(ValueError, match="Engineering Paper profile"):
        unprofiled.require_market_data_identity(
            policy_identity=profile.market_data_policy_identity,
        )


def test_engineering_profile_identity_persists_and_rejects_reopen_mismatches(
    tmp_path,
) -> None:
    seed = runtime_seed()
    initial_seed_id = seed.seed_id
    profile = engineering_profile()
    market_data_generation_identity = "sha256:market-data-generation"
    path = tmp_path / "engineering-runtime.db"
    policy = ingress_policy()
    run_identity = profile.bind_run(
        run_id=seed.run_id,
        market_data_generation_identity=market_data_generation_identity,
    )

    SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=policy,
        engineering_profile=profile,
        market_data_generation_identity=market_data_generation_identity,
    )

    with sqlite3.connect(path) as connection:
        seed_id, profile_json, run_identity_json = connection.execute(
            """
            SELECT seed_id, engineering_profile_json, engineering_run_identity_json
            FROM runtime_metadata
            WHERE singleton = 1
            """
        ).fetchone()

    assert seed_id == initial_seed_id
    assert json.loads(profile_json) == profile.evidence_metadata()
    assert json.loads(run_identity_json) == run_identity.evidence_metadata()
    assert seed.seed_id == initial_seed_id

    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=policy,
        engineering_profile=profile,
        market_data_generation_identity=market_data_generation_identity,
    )
    recovered = reopened.recover(
        recovered_at=DomainTime(BOUNDARY + timedelta(seconds=1)),
    )
    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert recovered.dispatch_interlock_active is True
    assert reopened.command_states() == ()

    with pytest.raises(ValueError, match="engineering profile identity"):
        SQLiteModeIsolatedRuntime(
            path,
            seed=seed,
            ingress_policy=policy,
            engineering_profile=engineering_profile(
                simulator_identity="sha256:changed-simulator",
            ),
            market_data_generation_identity=market_data_generation_identity,
        )

    with pytest.raises(ValueError, match="engineering profile identity"):
        SQLiteModeIsolatedRuntime(
            path,
            seed=seed,
            ingress_policy=policy,
            engineering_profile=profile,
            market_data_generation_identity="sha256:changed-generation",
        )

    with pytest.raises(ValueError, match="engineering profile identity"):
        SQLiteModeIsolatedRuntime(path, seed=seed, ingress_policy=policy)


def test_engineering_run_context_persists_and_rejects_reopen_mismatches(tmp_path) -> None:
    seed = runtime_seed()
    profile = engineering_profile()
    generation_identity = "sha256:market-data-generation"
    context = engineering_run_context(profile, seed.run_id)
    path = tmp_path / "engineering-context-runtime.db"
    policy = ingress_policy()

    SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=policy,
        engineering_profile=profile,
        market_data_generation_identity=generation_identity,
        engineering_run_context=context,
    )

    with sqlite3.connect(path) as connection:
        seed_id, context_json, context_identity = connection.execute(
            """
            SELECT seed_id, engineering_run_context_json,
                engineering_run_context_identity
            FROM runtime_metadata
            WHERE singleton = 1
            """
        ).fetchone()

    assert seed_id == seed.seed_id
    assert json.loads(context_json) == context.evidence_metadata()
    assert context_identity == context.identity

    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=policy,
        engineering_profile=profile,
        market_data_generation_identity=generation_identity,
        engineering_run_context=context,
    )
    recovered = reopened.recover(
        recovered_at=DomainTime(BOUNDARY + timedelta(seconds=1)),
    )
    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY

    with pytest.raises(ValueError, match="engineering run context identity"):
        SQLiteModeIsolatedRuntime(
            path,
            seed=seed,
            ingress_policy=policy,
            engineering_profile=profile,
            market_data_generation_identity=generation_identity,
            engineering_run_context=replace(
                context,
                allocation_source_identity="sha256:changed-allocation-source",
            ),
        )
    with pytest.raises(ValueError, match="engineering run context identity"):
        SQLiteModeIsolatedRuntime(
            path,
            seed=seed,
            ingress_policy=policy,
            engineering_profile=profile,
            market_data_generation_identity=generation_identity,
        )


@pytest.mark.parametrize(
    ("context_changes", "message"),
    (
        (
            {"run_id": content_identity("ticket108-invalid-run/v1", {})},
            "run identity",
        ),
        ({"profile_identity": "sha256:other-profile"}, "profile identity"),
        (
            {"strategy_configuration_identity": "sha256:other-configuration"},
            "strategy configuration identity",
        ),
        (
            {"symbol": "BTCUSD", "quote_asset": "USD"},
            "symbol and assets",
        ),
    ),
)
def test_engineering_run_context_must_match_seed_profile_and_strategy(
    tmp_path,
    context_changes: dict[str, object],
    message: str,
) -> None:
    seed = runtime_seed()
    profile = engineering_profile()
    path = tmp_path / "invalid-engineering-context.db"

    with pytest.raises(ValueError, match=message):
        SQLiteModeIsolatedRuntime(
            path,
            seed=seed,
            ingress_policy=ingress_policy(),
            engineering_profile=profile,
            market_data_generation_identity="sha256:market-data-generation",
            engineering_run_context=replace(
                engineering_run_context(profile, seed.run_id),
                **context_changes,
            ),
        )

    assert not path.exists()


def test_contextless_engineering_store_is_not_backfilled_on_reopen(tmp_path) -> None:
    seed = runtime_seed()
    profile = engineering_profile()
    generation_identity = "sha256:market-data-generation"
    path = tmp_path / "contextless-engineering-runtime.db"
    policy = ingress_policy()

    SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=policy,
        engineering_profile=profile,
        market_data_generation_identity=generation_identity,
    )
    SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=policy,
        engineering_profile=profile,
        market_data_generation_identity=generation_identity,
    )

    with pytest.raises(ValueError, match="engineering run context identity"):
        SQLiteModeIsolatedRuntime(
            path,
            seed=seed,
            ingress_policy=policy,
            engineering_profile=profile,
            market_data_generation_identity=generation_identity,
            engineering_run_context=engineering_run_context(profile, seed.run_id),
        )

    with sqlite3.connect(path) as connection:
        context_json, context_identity = connection.execute(
            """
            SELECT engineering_run_context_json,
                engineering_run_context_identity
            FROM runtime_metadata
            WHERE singleton = 1
            """
        ).fetchone()
    assert context_json is None
    assert context_identity is None


def test_market_ingress_is_generation_scoped_idempotent_and_journaled(tmp_path) -> None:
    seed = runtime_seed()
    generation_identity = "sha256:market-data-generation"
    path = tmp_path / "engineering-market-runtime.db"
    isolated = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=engineering_profile(),
        market_data_generation_identity=generation_identity,
    )
    item = market_trade_item(generation_identity=generation_identity)
    other_generation_item = market_trade_item(
        generation_identity="sha256:other-generation",
    )
    assert item.kind is IngressItemKind.MARKET_EVENT
    assert item.item_id != other_generation_item.item_id

    receipt = isolated.admit_transport_observation(
        item,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    duplicate = isolated.admit_transport_observation(
        item,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    conflicting_item = market_trade_item(
        generation_identity=generation_identity,
        price="100.01",
    )

    assert receipt.admitted is True
    assert duplicate.duplicate is True
    assert duplicate.ingress_sequence == receipt.ingress_sequence
    assert isolated.pending_ingress() == (item,)
    with pytest.raises(ValueError, match="conflicts with previously admitted content"):
        isolated.admit_transport_observation(
            conflicting_item,
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
        )
    with pytest.raises(ValueError, match="generation identity does not match"):
        isolated.admit_transport_observation(
            other_generation_item,
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
        )
    with pytest.raises(ValueError, match="persisted predecessor closure evidence"):
        isolated.admit_transport_observation(
            market_trade_item(
                generation_identity=generation_identity,
                continuity="gap",
            ),
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
        )
    assert isolated.pending_ingress() == (item,)

    entry = isolated.process_next(
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
    )

    assert entry is not None
    assert entry.item == item
    assert entry.changed_commands == ()
    assert entry.transition_payload is None
    assert entry.projection.processing_sequence == 1
    assert entry.projection.command_states == ()
    with sqlite3.connect(path) as connection:
        generation = connection.execute(
            "SELECT source_generation_identity FROM runtime_ingress",
        ).fetchone()
    assert generation == (generation_identity,)

    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=engineering_profile(),
        market_data_generation_identity=generation_identity,
    )
    recovered = reopened.recover(
        recovered_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
    )
    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert recovered.processing_sequence == 1
    assert recovered.command_states == ()
    assert reopened.pending_ingress() == ()
    assert reopened.rebuild_projection() == recovered


def test_market_ingress_round_trips_each_typed_event_on_its_own_stream(tmp_path) -> None:
    generation_identity = "sha256:market-data-generation"
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://public.example/stream",
        subscriptions=(
            "BTCEUR@trade",
            "BTCEUR@bookTicker",
            "BTCEUR@depth@100ms",
            "BTCEUR@aggTrade",
        ),
        source_identity=generation_identity,
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(BOUNDARY - timedelta(seconds=5)),
        ended_at=None,
    )
    event_time = DomainTime(BOUNDARY)
    received_time = DomainTime(BOUNDARY + timedelta(seconds=1))
    shared_key = "native-key-1"
    trade = market_trade_item(
        source_event_key=shared_key,
        generation=generation,
    )
    bbo = make_market_data_ingress_item(
        event=CanonicalEvent.create(
            schema="binance-spot-bbo/v1",
            source=EventSource(system="binance-public", stream="bbo"),
            source_event_key=shared_key,
            source_sequence=1,
            event_time=event_time,
            received_time=received_time,
            correlation_id="market:bbo",
            causation_id=None,
            payload={"bid_price": "99.99", "ask_price": "100.01"},
        ),
        market_event=BestBidOffer(
            schema_version="market-bbo/v1",
            source_event_key=shared_key,
            source_sequence=1,
            symbol="BTCEUR",
            event_time=event_time,
            received_time=received_time,
            bid_price="99.99",
            bid_quantity="0.5",
            ask_price="100.01",
            ask_quantity="0.4",
        ),
        generation=generation,
    )
    depth = make_market_data_ingress_item(
        event=CanonicalEvent.create(
            schema="binance-spot-depth-diff/v1",
            source=EventSource(system="binance-public", stream="depth"),
            source_event_key=shared_key,
            source_sequence=1,
            event_time=event_time,
            received_time=received_time,
            correlation_id="market:depth",
            causation_id=None,
            payload={"update_id": 1001, "bids": [["99.99", "0.5"]]},
        ),
        market_event=DepthDiff(
            schema_version="market-depth-diff/v1",
            source_event_key=shared_key,
            source_sequence=1,
            symbol="BTCEUR",
            event_time=event_time,
            received_time=received_time,
            update_id=1001,
            bids=(("99.99", "0.5"),),
            asks=(("100.01", "0.4"),),
        ),
        generation=generation,
    )
    aggregate_trade = market_aggregate_trade_item(
        generation=generation,
        source_event_key=shared_key,
    )
    depth_derived_bbo = depth_derived_bbo_item(generation=generation)
    assert isinstance(depth_derived_bbo.market_event, DepthDerivedBBOObservation)
    with pytest.raises(ValueError, match="transport generation identity"):
        replace(
            depth_derived_bbo,
            market_event=replace(
                depth_derived_bbo.market_event,
                transport_generation_identity=f"sha256:{'f' * 64}",
            ),
        )
    items = (trade, bbo, depth, aggregate_trade, depth_derived_bbo)
    isolated = SQLiteModeIsolatedRuntime(
        tmp_path / "market-event-codec-runtime.db",
        seed=runtime_seed(),
        ingress_policy=ingress_policy(),
        engineering_profile=engineering_profile(),
        market_data_generation_identity=generation_identity,
    )

    receipts = tuple(
        isolated.admit_transport_observation(
            item,
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
        )
        for item in items
    )
    aggregate_duplicate = isolated.admit_transport_observation(
        aggregate_trade,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    depth_derived_duplicate = isolated.admit_transport_observation(
        depth_derived_bbo,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    conflicting_aggregate_trade = market_aggregate_trade_item(
        generation=generation,
        source_event_key=shared_key,
        price="100.01",
    )

    assert all(receipt.admitted for receipt in receipts)
    assert len({item.item_id for item in items}) == 5
    assert aggregate_duplicate.duplicate is True
    assert depth_derived_duplicate.duplicate is True
    with pytest.raises(ValueError, match="conflicts with previously admitted content"):
        isolated.admit_transport_observation(
            conflicting_aggregate_trade,
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
        )
    assert isolated.pending_ingress() == items
    assert (
        isolated.pending_ingress()[3].event.payload["source_payload"]
        == (aggregate_trade.event.payload["source_payload"])
    )
    assert (
        isolated.pending_ingress()[4].event.payload["source_payload"]
        == (depth_derived_bbo.event.payload["source_payload"])
    )

    processed = tuple(
        isolated.process_next(
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
        )
        for _ in items
    )
    assert all(entry is not None for entry in processed)
    for entry, item in zip(processed, items, strict=True):
        assert entry.item == item
        assert entry.transition_payload is None
        assert entry.changed_commands == ()
        assert entry.projection.command_states == ()

    reopened = SQLiteModeIsolatedRuntime(
        tmp_path / "market-event-codec-runtime.db",
        seed=runtime_seed(),
        ingress_policy=ingress_policy(),
        engineering_profile=engineering_profile(),
        market_data_generation_identity=generation_identity,
    )
    recovered = reopened.recover(
        recovered_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
    )

    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert recovered.processing_sequence == len(items)
    assert recovered.command_states == ()
    assert reopened.pending_ingress() == ()
    assert reopened.rebuild_projection() == recovered


class _RuntimeIngressWebSocketSession:
    def __init__(self, messages: list[str]) -> None:
        self._messages = iter(messages)
        self._closed = threading.Event()
        self._idle_waited = False

    def recv(self, timeout: float) -> str | None:
        if self._closed.is_set():
            return None
        try:
            return next(self._messages)
        except StopIteration:
            if not self._idle_waited:
                self._idle_waited = True
                if self._closed.wait(0.1):
                    return None
            return None

    def close(self) -> None:
        self._closed.set()


class _RuntimeIngressWebSocketTransport:
    def __init__(self, session: _RuntimeIngressWebSocketSession) -> None:
        self.session = session

    def connect(self, url: str, *, config: BinancePublicMarketDataConfig):
        return self.session


class _RuntimeIngressDepthRestTransport:
    def get_depth_snapshot(
        self,
        *,
        symbol: str,
        limit: int,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> BinanceHttpResponse:
        payload = json.dumps(
            {
                "lastUpdateId": 100,
                "bids": [["0.1000", "2.00"]],
                "asks": [["0.2000", "3.00"]],
            },
            separators=(",", ":"),
        ).encode()
        return BinanceHttpResponse(status_code=200, headers={}, body=payload)


class _RuntimeIngressAggregateRestTransport:
    def __init__(self, responses: list[BinanceHttpResponse]) -> None:
        self.responses = list(responses)

    def get_aggregate_trades(
        self,
        *,
        symbol: str,
        from_id: int | None,
        limit: int,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> BinanceHttpResponse:
        time.sleep(0.01)
        return self.responses.pop(0)


def test_binance_connector_records_are_idempotent_noop_runtime_ingress(tmp_path) -> None:
    boundary_ms = int(BOUNDARY.timestamp() * 1000)
    policy = BinanceAggregateTradeReconciliationPolicy(
        max_aggregate_event_age_seconds=2.0,
        max_websocket_receive_age_seconds=1.0,
        max_rest_response_duration_seconds=2.0,
        max_rest_latest_trade_age_seconds=2.0,
        max_last_reconciled_aggregate_age_seconds=2.0,
        reconciliation_deadline_seconds=3.0,
        max_depth_event_age_seconds=2.0,
        max_depth_receive_age_seconds=1.0,
        max_aggregate_depth_event_skew_seconds=0.5,
        max_exchange_future_skew_seconds=0.25,
        rest_poll_interval_seconds=0.005,
        rest_weight_budget_per_minute=1200,
        max_pending_aggregate_events=256,
    )

    def aggregate_row(aggregate_id: int, trade_time_ms: int) -> dict[str, object]:
        return {
            "a": aggregate_id,
            "p": "0.00100",
            "q": "2.00",
            "f": aggregate_id * 2,
            "l": aggregate_id * 2 + 1,
            "T": trade_time_ms,
            "m": True,
            "M": True,
        }

    first_row = aggregate_row(100, boundary_ms + 400)
    reconciled_row = aggregate_row(101, boundary_ms + 900)
    aggregate_responses = [
        BinanceHttpResponse(
            status_code=200,
            headers={},
            body=json.dumps([first_row], separators=(",", ":")).encode(),
        ),
        BinanceHttpResponse(
            status_code=200,
            headers={},
            body=json.dumps([first_row, reconciled_row], separators=(",", ":")).encode(),
        ),
    ]

    def combined(stream: str, data: dict[str, object]) -> str:
        return json.dumps({"stream": stream, "data": data}, separators=(",", ":"))

    session = _RuntimeIngressWebSocketSession(
        [
            combined(
                "btceur@depth@100ms",
                {
                    "e": "depthUpdate",
                    "E": boundary_ms + 800,
                    "s": "BTCEUR",
                    "U": 100,
                    "u": 101,
                    "b": [["0.1000", "2.00"]],
                    "a": [["0.2000", "3.00"]],
                },
            ),
            combined(
                "btceur@aggTrade",
                {
                    "e": "aggTrade",
                    "E": boundary_ms + 950,
                    "s": "BTCEUR",
                    **reconciled_row,
                },
            ),
        ]
    )
    generation_identity = f"sha256:{'a' * 64}"
    connector = BinancePublicMarketDataConnector(
        BinancePublicMarketDataConfig(
            symbol="BTCEUR",
            aggregate_trade_stream_enabled=True,
            aggregate_trade_reconciliation_policy=policy,
            max_reconnects=0,
        ),
        websocket_transport=_RuntimeIngressWebSocketTransport(session),
        depth_rest_transport=_RuntimeIngressDepthRestTransport(),
        aggregate_trade_rest_transport=_RuntimeIngressAggregateRestTransport(
            aggregate_responses,
        ),
        wall_clock=lambda: DomainTime(BOUNDARY + timedelta(seconds=1)),
        monotonic_clock=time.monotonic,
        generation_identity_factory=lambda: generation_identity,
    )
    records = tuple(connector.records(max_reconnects=0))
    generation_started = next(
        record for record in records if isinstance(record, BinanceGenerationStarted)
    )
    aggregate_records = tuple(
        record for record in records if isinstance(record, BinanceAggregateTradeObservationRecord)
    )
    depth_records = tuple(
        record for record in records if isinstance(record, BinanceDepthDerivedBBOObservationRecord)
    )
    assert len(aggregate_records) == 1
    assert len(depth_records) == 1
    with pytest.raises(ValueError, match="source provenance conflicts"):
        replace(
            depth_records[0],
            observation=replace(
                depth_records[0].observation,
                event_time=DomainTime(
                    depth_records[0].observation.event_time.value + timedelta(milliseconds=1)
                ),
            ),
        )

    profile = engineering_profile(market_data_policy_identity=policy.identity)
    isolated = SQLiteModeIsolatedRuntime(
        tmp_path / "binance-market-ingress-runtime.db",
        seed=runtime_seed(),
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        market_data_generation_identity=generation_identity,
    )
    adapter = BinancePublicMarketDataRuntimeIngress(
        isolated,
        policy_identity=policy.identity,
    )
    adapter.bind_generation(generation_started)
    for continuity in ("gap", "proven"):
        with pytest.raises(ValueError, match="initial open generation"):
            adapter.bind_generation(
                BinanceGenerationStarted(
                    replace(
                        generation_started.generation,
                        predecessor_identity=f"sha256:{'b' * 64}",
                        continuity=continuity,
                    ),
                ),
            )
    source_records = (*aggregate_records, *depth_records)
    admissions = tuple(
        adapter.admit(
            record,
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
        )
        for record in source_records
    )

    assert all(receipt.admitted for receipt in admissions)
    pending = isolated.pending_ingress()
    assert len(pending) == 2
    pending_by_type = {type(item.market_event): item for item in pending}
    aggregate_item = pending_by_type[MarketAggregateTrade]
    depth_item = pending_by_type[DepthDerivedBBOObservation]
    aggregate_observation = aggregate_records[0].observation
    depth_observation = depth_records[0].observation
    assert aggregate_item.event.payload["source_payload"] == (
        aggregate_observation.source_row_payload
    )
    assert aggregate_item.event.payload["source_payload_sha256"] == (
        aggregate_observation.source_row_payload_sha256
    )
    assert aggregate_item.event.payload["rest_page_payload_sha256"] == (
        aggregate_observation.page_source_payload_sha256
    )
    assert aggregate_item.event.payload["rest_page_identity"] == (
        aggregate_observation.page_identity
    )
    assert aggregate_item.event.payload["market_data_policy_identity"] == policy.identity
    assert (
        depth_item.event.payload["source_payload"] == depth_records[0].source_event.source_payload
    )
    assert depth_item.event.payload["market_data_policy_identity"] == policy.identity
    assert depth_item.event.event_time == depth_observation.event_time

    duplicate_admissions = tuple(
        adapter.admit(
            record,
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
        )
        for record in source_records
    )
    assert all(receipt.duplicate and not receipt.admitted for receipt in duplicate_admissions)
    assert len(isolated.pending_ingress()) == 2

    initial_projection = isolated.projection()
    for offset in range(2):
        entry = isolated.process_next(
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=4 + offset)),
        )
        assert entry is not None
        assert entry.transition_payload is None
        assert entry.changed_commands == ()
        assert entry.projection.command_states == ()
        assert entry.projection.active_epoch_id == initial_projection.active_epoch_id
        assert entry.projection.proposed_epoch_id == initial_projection.proposed_epoch_id
        assert entry.projection.safety_posture == initial_projection.safety_posture
    assert isolated.pending_ingress() == ()

    reopened = SQLiteModeIsolatedRuntime(
        tmp_path / "binance-market-ingress-runtime.db",
        seed=runtime_seed(),
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        market_data_generation_identity=generation_identity,
    )
    recovered = reopened.recover(
        recovered_at=DomainTime(BOUNDARY + timedelta(seconds=6)),
    )
    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert recovered.processing_sequence == 2
    assert recovered.command_states == ()
    assert reopened.pending_ingress() == ()

    reopened_adapter = BinancePublicMarketDataRuntimeIngress(
        reopened,
        policy_identity=policy.identity,
    )
    reopened_adapter.bind_generation(generation_started)
    reopened_duplicates = tuple(
        reopened_adapter.admit(
            record,
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=7)),
        )
        for record in source_records
    )
    assert all(receipt.duplicate and not receipt.admitted for receipt in reopened_duplicates)
    assert reopened.pending_ingress() == ()
    recovered_again = reopened.recover(
        recovered_at=DomainTime(BOUNDARY + timedelta(seconds=8)),
    )
    assert recovered_again.runtime_phase is RuntimePhase.FROZEN_READY
    assert recovered_again.command_states == ()


def test_runtime_metadata_migrates_existing_seed_rows_without_changing_identity(
    tmp_path,
) -> None:
    seed = runtime_seed()
    path = tmp_path / "legacy-runtime.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE runtime_metadata (
                singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                seed_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                environment TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO runtime_metadata (singleton, seed_id, run_id, environment)
            VALUES (1, ?, ?, ?)
            """,
            (seed.seed_id, seed.run_id, seed.environment),
        )

    isolated = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
    )

    with sqlite3.connect(path) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(runtime_metadata)")}
        nullable_columns = {
            str(row[1]): int(row[3])
            for row in connection.execute("PRAGMA table_info(runtime_metadata)")
        }
        metadata = connection.execute(
            """
            SELECT seed_id, engineering_profile_json, engineering_run_identity_json,
                engineering_run_context_json, engineering_run_context_identity
            FROM runtime_metadata
            WHERE singleton = 1
            """
        ).fetchone()

    assert "engineering_profile_json" in columns
    assert "engineering_run_identity_json" in columns
    assert "engineering_run_context_json" in columns
    assert "engineering_run_context_identity" in columns
    assert nullable_columns["engineering_run_context_json"] == 0
    assert nullable_columns["engineering_run_context_identity"] == 0
    assert metadata == (seed.seed_id, None, None, None, None)
    assert isolated.projection().run_id == seed.run_id
    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
    )
    assert reopened.projection().run_id == seed.run_id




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


def test_runtime_ingress_migrates_to_generation_scoped_source_identity(tmp_path) -> None:
    seed = runtime_seed()
    path = tmp_path / "legacy-ingress-runtime.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE runtime_ingress (
                ingress_sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id TEXT NOT NULL UNIQUE,
                source_system TEXT NOT NULL,
                source_stream TEXT NOT NULL,
                source_event_key TEXT NOT NULL,
                admitted_at TEXT NOT NULL,
                item_json TEXT NOT NULL,
                item_bytes INTEGER NOT NULL,
                processed INTEGER NOT NULL DEFAULT 0,
                processing_sequence INTEGER UNIQUE
            )
            """
        )
        connection.execute(
            """
            CREATE UNIQUE INDEX runtime_ingress_source_idx
            ON runtime_ingress (source_system, source_stream, source_event_key)
            """
        )
        connection.execute(
            """
            INSERT INTO runtime_ingress (
                item_id, source_system, source_stream, source_event_key,
                admitted_at, item_json, item_bytes
            ) VALUES ('legacy-item', 'binance-public', 'trade', 'trade-1', 'time', '{}', 2)
            """
        )

    SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
    )

    with sqlite3.connect(path) as connection:
        columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(runtime_ingress)")
        }
        migrated_generation = connection.execute(
            "SELECT source_generation_identity FROM runtime_ingress WHERE item_id = 'legacy-item'",
        ).fetchone()
        index_columns = tuple(
            str(row[2])
            for row in connection.execute("PRAGMA index_info(runtime_ingress_source_idx)")
        )
        connection.execute(
            """
            INSERT INTO runtime_ingress (
                item_id, source_system, source_stream, source_generation_identity,
                source_event_key, admitted_at, item_json, item_bytes
            ) VALUES ('new-generation-item', 'binance-public', 'trade',
                      'sha256:next-generation', 'trade-1', 'time', '{}', 2)
            """
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO runtime_ingress (
                    item_id, source_system, source_stream, source_generation_identity,
                    source_event_key, admitted_at, item_json, item_bytes
                ) VALUES ('legacy-duplicate', 'binance-public', 'trade',
                          '', 'trade-1', 'time', '{}', 2)
                """
            )

    assert "source_generation_identity" in columns
    assert migrated_generation == ("",)
    assert index_columns == (
        "source_system",
        "source_stream",
        "source_generation_identity",
        "source_event_key",
    )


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


@pytest.mark.parametrize("with_context", (False, True))
def test_engineering_bootstrap_is_rejected_before_outbox_creation(
    tmp_path,
    with_context: bool,
) -> None:
    seed = replace(runtime_seed(), environment="PAPER_SIMULATED")
    generation_identity = "sha256:market-data-generation"
    profile = engineering_profile()
    policy = ingress_policy()
    path = tmp_path / f"paper-bootstrap-blocked-{with_context}.db"
    context = engineering_run_context(profile, seed.run_id) if with_context else None
    isolated = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=policy,
        engineering_profile=profile,
        market_data_generation_identity=generation_identity,
        engineering_run_context=context,
    )
    item = adaptation_item()
    isolated.admit_transport_observation(
        item,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )

    prior = isolated.projection()
    with pytest.raises(ValueError, match="canonical online order intent"):
        isolated.process_next(
            committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
        )

    assert isolated.projection() == prior
    assert isolated.command_states() == ()
    assert len(isolated.pending_ingress()) == 1
    assert (
        isolated.dispatch_next(
            PaperModeAdapter(),
            dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
        )
        is None
    )
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM runtime_outbox").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM runtime_journal").fetchone()[0] == 0
        assert (
            connection.execute(
                "SELECT processed FROM runtime_ingress WHERE item_id = ?",
                (item.item_id,),
            ).fetchone()[0]
            == 0
        )


def test_engineering_dispatch_blocks_preexisting_unprovenanced_placement(
    tmp_path,
) -> None:
    seed = replace(runtime_seed(), environment="PAPER_SIMULATED")
    path = tmp_path / "legacy-engineering-placement.db"
    policy = ingress_policy()
    legacy = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=policy,
    )
    legacy.admit_transport_observation(
        adaptation_item(),
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    legacy.process_next(
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    profile = engineering_profile()
    generation_identity = "sha256:market-data-generation"
    run_identity = profile.bind_run(
        run_id=seed.run_id,
        market_data_generation_identity=generation_identity,
    )
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            UPDATE runtime_metadata
            SET engineering_profile_json = ?,
                engineering_run_identity_json = ?
            WHERE singleton = 1
            """,
            (
                json.dumps(profile.evidence_metadata(), sort_keys=True, separators=(",", ":")),
                json.dumps(run_identity.evidence_metadata(), sort_keys=True, separators=(",", ":")),
            ),
        )

    engineering = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=policy,
        engineering_profile=profile,
        market_data_generation_identity=generation_identity,
    )
    before = engineering.command_states()[0]
    with pytest.raises(ValueError, match="canonical online order intent"):
        engineering.dispatch_next(
            DeterministicFakeVenueAdapter(),
            dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
        )

    after = engineering.command_states()[0]
    assert after == before
    assert after.dispatch_attempts == 0


def test_engineering_runtime_can_process_existing_placement_acknowledgement(
    tmp_path,
) -> None:
    seed = replace(runtime_seed(), environment="PAPER_SIMULATED")
    path = tmp_path / "engineering-existing-acknowledgement.db"
    policy = ingress_policy()
    legacy = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=policy,
    )
    legacy.admit_transport_observation(
        adaptation_item(),
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=2)),
    )
    legacy.process_next(
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=3)),
    )
    acknowledgement = legacy.dispatch_next(
        DeterministicFakeVenueAdapter(
            {
                CommandIntentKind.BOOTSTRAP_BUY: FakeVenuePlan(
                    acknowledgement=CommandAcknowledgement.ACCEPTED,
                    venue_order_state=VenueOrderState.OPEN,
                    reason="accepted_before_profile_reopen",
                )
            }
        ),
        dispatched_at=DomainTime(BOUNDARY + timedelta(seconds=4)),
    )
    assert acknowledgement is not None
    legacy.admit_transport_observation(
        acknowledgement,
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=5)),
    )

    profile = engineering_profile()
    generation_identity = "sha256:market-data-generation"
    run_identity = profile.bind_run(
        run_id=seed.run_id,
        market_data_generation_identity=generation_identity,
    )
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            UPDATE runtime_metadata
            SET engineering_profile_json = ?,
                engineering_run_identity_json = ?
            WHERE singleton = 1
            """,
            (
                json.dumps(profile.evidence_metadata(), sort_keys=True, separators=(",", ":")),
                json.dumps(run_identity.evidence_metadata(), sort_keys=True, separators=(",", ":")),
            ),
        )

    engineering = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=policy,
        engineering_profile=profile,
        market_data_generation_identity=generation_identity,
    )
    processed = engineering.process_next(
        committed_at=DomainTime(BOUNDARY + timedelta(seconds=6)),
    )

    assert processed is not None
    assert len(engineering.command_states()) == 1
    assert engineering.command_states()[0].lifecycle is CommandLifecycle.CONFIRMED_ACCEPTED
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM runtime_outbox").fetchone()[0] == 1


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
