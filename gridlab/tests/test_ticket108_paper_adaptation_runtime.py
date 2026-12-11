from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.binance_public import (
    BinanceGenerationStarted,
    BinancePublicMarketDataConfig,
    normalize_binance_public_message,
)
from gridlab.runtime.isolated import (
    IngressItemKind,
    RuntimeCrashBoundary,
    SQLiteModeIsolatedRuntime,
)
from gridlab.runtime.market_data import MarketDataGeneration
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from test_ticket21_online_runtime import (
    engineering_profile,
    engineering_run_context,
    ingress_policy,
    runtime_seed,
)


UTC = timezone.utc
START = DomainTime(datetime(2026, 12, 4, 12, 0, tzinfo=UTC))
GENERATION_ID = "sha256:" + "a" * 64
MARKET_POLICY_ID = "sha256:" + "b" * 64


def _generation() -> MarketDataGeneration:
    return MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://stream.binance.com:9443/ws",
        subscriptions=("btceur@kline_1m",),
        source_identity=GENERATION_ID,
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=START,
        ended_at=None,
    )


def _runtime(
    path,
    *,
    observation_window: timedelta = timedelta(minutes=3),
    max_ingress_items: int = 8,
):
    seed = runtime_seed()
    adaptation_policy = replace(
        seed.active_epoch.configuration.adaptation_policy,
        observation_window=observation_window,
        maximum_observation_age=timedelta(minutes=5),
    )
    configuration = replace(
        seed.active_epoch.configuration,
        adaptation_policy=adaptation_policy,
    )
    decision = replace(
        seed.active_epoch.decision,
        policy_id=adaptation_policy.policy_id,
    )
    epoch = replace(
        seed.active_epoch,
        configuration=configuration,
        decision=decision,
    )
    seed = replace(seed, environment="ENGINEERING_PAPER", active_epoch=epoch)
    execution_policy = EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.001"),
        fee_asset="EUR",
        base_asset="BTC",
        quote_asset="EUR",
        participation_cap=Decimal("0.05"),
        queue_ahead=Decimal("0"),
        max_open_orders=10,
        initial_roles=("BUY",),
    )
    profile = replace(
        engineering_profile(
            simulator_identity=execution_policy.identity,
            market_data_policy_identity=MARKET_POLICY_ID,
        ),
        strategy_configuration_identity=configuration.configuration_id,
    )
    context = engineering_run_context(profile, seed.run_id)
    runtime = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(max_items=max_ingress_items),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        market_data_generation_identity=GENERATION_ID,
    )
    ingress = BinancePublicMarketDataRuntimeIngress(
        runtime,
        policy_identity=MARKET_POLICY_ID,
    )
    generation = _generation()
    ingress.bind_generation(BinanceGenerationStarted(generation))
    return runtime, ingress, seed, profile, context, generation, execution_policy


def _closed_kline(minute: int, generation: MarketDataGeneration):
    opened_at = START.value + timedelta(minutes=minute)
    open_time_ms = int(opened_at.timestamp() * 1000)
    event_time_ms = open_time_ms + 60_000
    received_at = DomainTime(opened_at + timedelta(minutes=1, seconds=1))
    raw = json.dumps(
        {
            "stream": "btceur@kline_1m",
            "data": {
                "e": "kline",
                "E": event_time_ms,
                "s": "BTCEUR",
                "k": {
                    "t": open_time_ms,
                    "T": open_time_ms + 59_999,
                    "s": "BTCEUR",
                    "i": "1m",
                    "f": 1,
                    "L": 2,
                    "o": "100",
                    "c": "100",
                    "h": "101",
                    "l": "99",
                    "v": "2",
                    "n": 2,
                    "x": True,
                    "q": "200",
                    "V": "1",
                    "Q": "100",
                    "B": "0",
                },
            },
        },
        separators=(",", ":"),
    )
    record = normalize_binance_public_message(
        raw,
        config=BinancePublicMarketDataConfig(
            symbol="BTCEUR",
            kline_1m_enabled=True,
            max_exchange_event_age_seconds=2.0,
            max_exchange_future_skew_seconds=1.0,
        ),
        received_time=received_at,
        generation_identity=generation.source_identity,
    )
    assert record is not None and record.closed_kline is not None
    return record


def test_closed_klines_create_durable_generation_bound_rolling_adaptation_observations(tmp_path):
    path = tmp_path / "paper-adaptation-runtime.sqlite3"
    runtime, ingress, seed, profile, context, generation, execution_policy = _runtime(path)
    records = tuple(_closed_kline(index, generation) for index in range(3))

    for index, record in enumerate(records):
        received_at = record.closed_kline.received_time
        assert received_at is not None
        receipt = ingress.admit_closed_kline(
            record,
            committed_at=DomainTime(received_at.value + timedelta(milliseconds=10)),
        )
        assert receipt.admitted
        processed = runtime.process_next(
            committed_at=DomainTime(received_at.value + timedelta(milliseconds=20))
        )
        assert processed is not None
        assert processed.item.kind is IngressItemKind.MARKET_EVENT
        if index < 2:
            assert not any(
                item.kind is IngressItemKind.ADAPTATION_OBSERVATION
                for item in runtime.pending_ingress()
            )
        elif index == 2:
            assert (
                sum(
                    item.kind is IngressItemKind.ADAPTATION_OBSERVATION
                    for item in runtime.pending_ingress()
                )
                == 1
            )

    observation_items = tuple(
        item
        for item in runtime.pending_ingress()
        if item.kind is IngressItemKind.ADAPTATION_OBSERVATION
    )
    assert len(observation_items) == 1
    observed_item = observation_items[0]
    observation = observed_item.adaptation_observation
    assert observation is not None
    assert observation.complete
    assert observation.expected_count == observation.observed_count == 3
    assert observation.source.stream == f"kline_1m:{GENERATION_ID}"
    assert records[-1].canonical_event is not None
    assert observed_item.event.causation_id == records[-1].canonical_event.event_id
    last_received_at = records[-1].closed_kline.received_time
    assert last_received_at is not None
    assert observed_item.source_generation_identity == generation.source_identity

    duplicate = ingress.admit_closed_kline(
        records[-1],
        committed_at=DomainTime(last_received_at.value + timedelta(milliseconds=40)),
    )
    assert duplicate.duplicate
    commands_before_recovery = tuple(runtime.command_states())
    allocation_before_recovery = runtime.allocation_projection().fingerprint

    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(max_items=8),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        market_data_generation_identity=GENERATION_ID,
    )
    recovered = reopened.recover(
        recovered_at=DomainTime(last_received_at.value + timedelta(milliseconds=60))
    )
    assert recovered.runtime_phase.value == "FROZEN_READY"
    assert not reopened.pending_ingress()
    assert tuple(reopened.command_states()) == commands_before_recovery
    assert reopened.allocation_projection().fingerprint == allocation_before_recovery
    assert (
        reopened.process_next(
            committed_at=DomainTime(last_received_at.value + timedelta(milliseconds=70))
        )
        is None
    )


def test_closed_kline_gap_freezes_with_a_durable_refusal_instead_of_stalling(tmp_path):
    runtime, ingress, _seed, _profile, _context, generation, _policy = _runtime(
        tmp_path / "paper-adaptation-gap.sqlite3"
    )
    records = tuple(_closed_kline(minute, generation) for minute in (0, 2, 3))

    for index, record in enumerate(records):
        received_at = record.closed_kline.received_time
        assert received_at is not None
        assert ingress.admit_closed_kline(
            record,
            committed_at=DomainTime(received_at.value + timedelta(milliseconds=10)),
        ).admitted
        entry = runtime.process_next(
            committed_at=DomainTime(received_at.value + timedelta(milliseconds=20))
        )
        assert entry is not None
        if index < len(records) - 1:
            assert (
                entry.transition_payload is None
                or entry.transition_payload.get("kind") != "paper-adaptation-refusal/v1"
            )

    assert entry.transition_payload is not None
    assert entry.transition_payload["kind"] == "paper-adaptation-refusal/v1"
    assert (
        entry.transition_payload["refusal_reason"] == "paper_adaptation_window_invalid:ValueError"
    )
    assert runtime.projection().safety_posture.value == "FROZEN"
    assert runtime.projection().dispatch_interlock_active
    assert not any(
        item.kind is IngressItemKind.ADAPTATION_OBSERVATION for item in runtime.pending_ingress()
    )
    assert (
        runtime.process_next(
            committed_at=DomainTime(received_at.value + timedelta(milliseconds=30))
        )
        is None
    )


def test_adaptation_backpressure_freezes_before_queuing_observation(tmp_path):
    runtime, ingress, _seed, _profile, _context, generation, _policy = _runtime(
        tmp_path / "paper-adaptation-backpressure.sqlite3",
        max_ingress_items=1,
    )
    records = tuple(_closed_kline(minute, generation) for minute in range(3))

    for record in records:
        received_at = record.closed_kline.received_time
        assert received_at is not None
        assert ingress.admit_closed_kline(
            record,
            committed_at=DomainTime(received_at.value + timedelta(milliseconds=10)),
        ).admitted
        entry = runtime.process_next(
            committed_at=DomainTime(received_at.value + timedelta(milliseconds=20))
        )
        assert entry is not None

    assert entry.transition_payload is not None
    assert entry.transition_payload["kind"] == "paper-adaptation-refusal/v1"
    assert entry.transition_payload["refusal_reason"] == "paper_adaptation_ingress_backpressure"
    assert runtime.projection().safety_posture.value == "FROZEN"
    assert runtime.projection().dispatch_interlock_active
    assert not any(
        item.kind is IngressItemKind.ADAPTATION_OBSERVATION for item in runtime.pending_ingress()
    )


def test_adaptation_window_cap_accepts_24_hours_and_rejects_larger_before_store_open(tmp_path):
    supported_path = tmp_path / "paper-adaptation-24h.sqlite3"
    _runtime(supported_path, observation_window=timedelta(hours=24))
    assert supported_path.exists()

    unsupported_path = tmp_path / "paper-adaptation-over-cap.sqlite3"
    try:
        _runtime(
            unsupported_path,
            observation_window=timedelta(hours=24, minutes=1),
        )
    except ValueError as exc:
        assert "supported 24-hour limit" in str(exc)
    else:
        raise AssertionError("oversized Engineering Paper adaptation window was accepted")
    assert not unsupported_path.exists()


def test_kline_and_derived_adaptation_ingress_roll_back_together_on_crash(tmp_path):
    path = tmp_path / "paper-adaptation-crash.sqlite3"
    runtime, ingress, seed, profile, context, generation, execution_policy = _runtime(path)
    records = tuple(_closed_kline(index, generation) for index in range(3))
    for record in records[:-1]:
        received_at = record.closed_kline.received_time
        assert received_at is not None
        assert ingress.admit_closed_kline(
            record,
            committed_at=DomainTime(received_at.value + timedelta(milliseconds=10)),
        ).admitted
        assert (
            runtime.process_next(
                committed_at=DomainTime(received_at.value + timedelta(milliseconds=20))
            )
            is not None
        )

    last_record = records[-1]
    last_received_at = last_record.closed_kline.received_time
    assert last_received_at is not None
    last_receipt = ingress.admit_closed_kline(
        last_record,
        committed_at=DomainTime(last_received_at.value + timedelta(milliseconds=10)),
    )
    assert last_receipt.admitted
    try:
        runtime.process_next(
            committed_at=DomainTime(last_received_at.value + timedelta(milliseconds=20)),
            crash_after=RuntimeCrashBoundary.PROJECTION_UPDATED,
        )
    except RuntimeError as exc:
        assert "PROJECTION_UPDATED" in str(exc)
    else:
        raise AssertionError("injected Kline processing crash did not occur")

    assert not any(
        item.kind is IngressItemKind.ADAPTATION_OBSERVATION for item in runtime.pending_ingress()
    )
    assert any(item.item_id == last_receipt.item_id for item in runtime.pending_ingress())

    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(max_items=8),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        market_data_generation_identity=GENERATION_ID,
    )
    recovered = reopened.recover(
        recovered_at=DomainTime(last_received_at.value + timedelta(milliseconds=30))
    )
    assert recovered.runtime_phase.value == "FROZEN_READY"
    # Recovery reprocesses the rolled-back Kline and its child observation once.
    assert recovered.processing_sequence == 4
    assert (
        reopened.process_next(
            committed_at=DomainTime(last_received_at.value + timedelta(milliseconds=40))
        )
        is None
    )
    assert not any(
        item.kind is IngressItemKind.ADAPTATION_OBSERVATION for item in reopened.pending_ingress()
    )
