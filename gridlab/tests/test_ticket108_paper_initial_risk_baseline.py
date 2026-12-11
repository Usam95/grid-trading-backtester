from __future__ import annotations

import json
import hashlib
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.engineering_profile import EngineeringPaperProfile
from gridlab.runtime.isolated import (
    DecisionReadiness,
    RuntimeCrashBoundary,
    RuntimePhase,
    SafetyPosture,
    SQLiteModeIsolatedRuntime,
    _encode_ingress_item,
    make_engineering_allocation_ingress_item,
)
from gridlab.runtime.market_data import MarketDataGeneration
from gridlab.runtime.paper_launch import _market_policy
from gridlab.runtime.paper_policy import EngineeringPaperExecutionPolicy
from gridlab.runtime.paper_safety_inputs import PaperLiquidationCostPolicyV1
from gridlab.runtime.paper_store import PaperSnapshotStoreError
from test_ticket21_online_runtime import (
    depth_derived_bbo_item,
    ingress_policy,
    runtime_seed,
)


AT = DomainTime(datetime(2025, 1, 2, 8, 0, tzinfo=timezone.utc))
MARKET_POLICY_ID = _market_policy().identity
GENERATION_ID = f"sha256:{'b' * 64}"


def _generation() -> MarketDataGeneration:
    return MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://stream.binance.com:9443/ws",
        subscriptions=("btceur@depth@100ms",),
        source_identity=GENERATION_ID,
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=AT,
        ended_at=None,
    )


def _cost_policy(*, fee_rate: str = "0.001") -> PaperLiquidationCostPolicyV1:
    values = {
        "fee_asset": "EUR",
        "quote_fee_rate": ExactDecimal.parse(fee_rate, kind="rate"),
        "price_impact_rate": ExactDecimal.parse("0.002", kind="rate"),
    }
    return PaperLiquidationCostPolicyV1(
        schema_version="engineering-paper-liquidation-cost-policy/v1",
        **values,
        policy_identity=content_identity("engineering-paper-liquidation-cost-policy/v1", values),
    )


def _configured_runtime(
    path, *, maximum_age: timedelta = timedelta(seconds=4), posture: SafetyPosture | None = None
):
    seed = replace(runtime_seed(), environment="ENGINEERING_PAPER")
    if posture is not None:
        seed = replace(seed, safety=replace(seed.safety, posture=posture))
    execution_policy = EngineeringPaperExecutionPolicy(
        fee_rate=Decimal("0.001"),
        fee_asset="EUR",
        base_asset="BTC",
        quote_asset="EUR",
        participation_cap=Decimal("0.25"),
        queue_ahead=Decimal("0"),
        max_open_orders=10,
        initial_roles=("BUY", "SELL"),
    )
    profile = EngineeringPaperProfile(
        strategy_configuration_identity=seed.active_epoch.configuration.configuration_id,
        source_identity=f"sha256:{'c' * 64}",
        build_identity=f"sha256:{'d' * 64}",
        release_identity=f"sha256:{'e' * 64}",
        simulator_identity=execution_policy.identity,
        market_data_policy_identity=MARKET_POLICY_ID,
    )
    from test_ticket21_online_runtime import engineering_run_context

    context = engineering_run_context(profile, seed.run_id)
    runtime = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        paper_liquidation_cost_policy=_cost_policy(),
        paper_valuation_maximum_age=maximum_age,
        market_data_generation_identity=GENERATION_ID,
        paper_market_freshness_policy=_market_policy(),
    )
    return runtime, seed, profile, context, execution_policy


def _commit_allocation(runtime, context) -> None:
    item = make_engineering_allocation_ingress_item(
        context=context,
        event_time=AT,
        received_time=DomainTime(AT.value + timedelta(milliseconds=100)),
    )
    receipt = runtime.admit_transport_observation(
        item,
        committed_at=DomainTime(AT.value + timedelta(milliseconds=200)),
    )
    assert receipt.admitted
    entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(milliseconds=300)))
    assert entry is not None
    assert runtime.allocation_projection().processing_position > 0


def _admit_depth(runtime, *, committed_at: DomainTime | None = None):
    item = depth_derived_bbo_item(
        generation=_generation(),
        policy_identity=MARKET_POLICY_ID,
    )
    receipt = runtime.admit_transport_observation(
        item,
        committed_at=committed_at or DomainTime(AT.value + timedelta(seconds=1)),
    )
    assert receipt.admitted
    return item, receipt


def _depth_item_at(
    *, event_time: DomainTime, received_time: DomainTime, source_sequence: int = 1002
):
    base = depth_derived_bbo_item(
        generation=_generation(),
        policy_identity=MARKET_POLICY_ID,
    )
    source_event_key = f"binance-depth-derived-bbo:BTCEUR:sha256:{'d' * 64}:{source_sequence}"
    source_payload = json.dumps(
        {
            "e": "depthUpdate",
            "E": int(event_time.value.timestamp() * 1000),
            "s": "BTCEUR",
            "U": source_sequence - 1,
            "u": source_sequence,
            "b": [["99.99", "0.7"]],
            "a": [["100.01", "0.4"]],
        },
        separators=(",", ":"),
    )
    source_payload_identity = hashlib.sha256(source_payload.encode("utf-8")).hexdigest()
    observation = replace(
        base.market_event,
        source_event_key=source_event_key,
        source_sequence=source_sequence,
        event_time=event_time,
        received_time=received_time,
        first_update_id=source_sequence - 1,
        final_update_id=source_sequence,
        source_payload_identity=source_payload_identity,
    )
    payload = {
        **base.event.payload,
        "symbol": observation.symbol,
        "first_update_id": observation.first_update_id,
        "final_update_id": observation.final_update_id,
        "source_event_time": event_time.identity_payload(),
        "source_received_time": received_time.identity_payload(),
        "source_payload": source_payload,
        "source_payload_sha256": source_payload_identity,
        "source_payload_identity": source_payload_identity,
    }
    event = CanonicalEvent.create(
        schema=base.event.schema,
        source=EventSource(system="binance-public", stream="depth-derived-bbo"),
        source_event_key=source_event_key,
        source_sequence=source_sequence,
        event_time=event_time,
        received_time=received_time,
        correlation_id=f"market:{source_event_key}",
        causation_id=None,
        payload=payload,
    )
    return replace(base, event=event, market_event=observation)


def test_initial_risk_baseline_commits_once_with_source_provenance_and_survives_reopen(
    tmp_path,
) -> None:
    path = tmp_path / "paper-risk-baseline.sqlite"
    runtime, seed, profile, context, execution_policy = _configured_runtime(path)
    _commit_allocation(runtime, context)
    prior = runtime.projection()
    item, _ = _admit_depth(runtime)

    entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))
    assert entry is not None
    baseline = runtime.projection().paper_initial_risk_baseline
    assert baseline is not None
    assert baseline.baselines.initial_equity == baseline.conservative_equity
    assert baseline.baselines.risk_day_baseline == baseline.conservative_equity
    assert baseline.baselines.run_high_water_mark == baseline.conservative_equity
    assert not baseline.baselines.prior_daily_loss_latched
    assert not baseline.baselines.prior_run_drawdown_latched
    assert not baseline.baselines.guardrail_recovery_approved
    assert not baseline.baselines.global_stop_latched
    assert baseline.source_event_identity == item.event.event_id
    assert baseline.depth_observation_identity == item.market_event.content_identity
    assert baseline.allocation_fingerprint == runtime.allocation_projection().fingerprint
    assert baseline.snapshot_identity
    assert baseline.processing_sequence == entry.processing_sequence
    assert baseline.risk_day_utc == "2025-01-02"
    assert entry.transition_payload["baseline_identity"] == baseline.identity
    assert entry.transition_payload["source_fingerprint"] == baseline.source_fingerprint
    assert runtime.projection().runtime_phase is prior.runtime_phase

    duplicate = runtime.admit_transport_observation(
        item,
        committed_at=DomainTime(AT.value + timedelta(seconds=3)),
    )
    assert duplicate.duplicate
    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        paper_liquidation_cost_policy=_cost_policy(),
        paper_valuation_maximum_age=timedelta(seconds=4),
        market_data_generation_identity=GENERATION_ID,
        paper_market_freshness_policy=_market_policy(),
    )
    recovered = reopened.recover(recovered_at=DomainTime(AT.value + timedelta(seconds=4)))
    assert recovered.paper_initial_risk_baseline is not None
    assert recovered.paper_initial_risk_baseline.identity == baseline.identity


def test_start_enables_operation_from_the_unevaluated_launcher_seed_posture(tmp_path) -> None:
    from gridlab.runtime.isolated import (
        OperatorCommandKind,
        OperatorCommandLifecycle,
        OperatorCommandRequest,
    )

    runtime, seed, _profile, context, _policy = _configured_runtime(
        tmp_path / "paper-seed-posture-start.sqlite", posture=SafetyPosture.FROZEN
    )
    _commit_allocation(runtime, context)
    _admit_depth(runtime)
    assert runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))
    projection = runtime.projection()
    assert projection.safety_posture is SafetyPosture.FROZEN
    assert projection.paper_safety_runtime_state is None

    requested = DomainTime(AT.value + timedelta(seconds=3))
    receipt = runtime.admit_operator_command(
        OperatorCommandRequest(
            schema_version="operator-command-request/v1",
            kind=OperatorCommandKind.START,
            operator_id="local-engineering-operator",
            environment="ENGINEERING_PAPER",
            run_id=seed.run_id,
            idempotency_key="seed-posture-start",
            nonce="seed-posture-start-nonce",
            requested_at=requested,
            expires_at=DomainTime(requested.value + timedelta(minutes=1)),
        ),
        admitted_at=requested,
    )
    assert receipt.admitted, receipt.refusal_reason
    result = runtime.confirm_operator_command(
        receipt.command_id, confirmed_at=DomainTime(requested.value + timedelta(milliseconds=1))
    )

    assert result.lifecycle is OperatorCommandLifecycle.APPLIED
    started = runtime.projection()
    assert started.runtime_phase is RuntimePhase.OPERATING
    assert not started.dispatch_interlock_active
    assert started.safety_posture is not SafetyPosture.FROZEN
    assert runtime.operating_boundaries(after_sequence=0)[-1].enabled is True


def test_start_keeps_a_latched_freeze_that_current_safety_established(tmp_path) -> None:
    from gridlab.runtime.isolated import _apply_start_safety_posture

    assert _apply_start_safety_posture(SafetyPosture.FROZEN, safety_state=object()) is (
        SafetyPosture.FROZEN
    )
    assert _apply_start_safety_posture(SafetyPosture.FROZEN, safety_state=None) is (
        SafetyPosture.NORMAL
    )
    assert _apply_start_safety_posture(SafetyPosture.CLOSED, safety_state=None) is (
        SafetyPosture.CLOSED
    )


def test_prebaseline_aggregate_trade_allows_baseline_and_preserves_sequence(tmp_path) -> None:
    from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
    from gridlab.runtime.binance_public import BinanceGenerationStarted
    from gridlab.runtime.paper_snapshot_codec import decode_snapshot
    from test_ticket108_process_next_canonical_orders import _later_aggregate_trade_record

    path = tmp_path / "paper-trade-before-baseline.sqlite"
    runtime, seed, profile, context, execution_policy = _configured_runtime(path)
    _commit_allocation(runtime, context)
    event_time = DomainTime(AT.value + timedelta(milliseconds=500))
    record = _later_aggregate_trade_record(
        generation=_generation(), policy=_market_policy(), price="100", event_time=event_time
    )
    ingress = BinancePublicMarketDataRuntimeIngress(runtime, policy_identity=MARKET_POLICY_ID)
    ingress.bind_generation(BinanceGenerationStarted(record.generation))
    receipt = ingress.admit(record, committed_at=event_time)
    assert receipt.admitted
    trade_entry = runtime.process_next(committed_at=event_time)
    assert trade_entry is not None
    assert trade_entry.item.aggregate_trade_observation == record
    assert trade_entry.transition_payload["kind"] == "paper-market-observation/v1"
    with runtime._connect() as connection:
        snapshot = decode_snapshot(
            connection.execute(
                "SELECT payload FROM engineering_paper_snapshots WHERE run_id = ?",
                (context.run_id,),
            ).fetchone()[0]
        )
    assert snapshot.engineering_sequences_by_generation == ((GENERATION_ID, 24),)
    assert snapshot.engineering_seen_aggregate_ids == ("BTCEUR:24",)
    assert not snapshot.state.orders
    assert not snapshot.state.fills

    depth = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(seconds=1)),
        received_time=DomainTime(AT.value + timedelta(seconds=1, milliseconds=20)),
    )
    assert runtime.admit_transport_observation(
        depth, committed_at=DomainTime(AT.value + timedelta(seconds=1, milliseconds=30))
    ).admitted
    entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))
    assert entry is not None
    assert entry.transition_payload["kind"] == "paper-initial-risk-baseline/v1"
    assert runtime.projection().paper_initial_risk_baseline is not None
    assert runtime.projection().runtime_phase is RuntimePhase.FROZEN_READY
    assert ingress.admit(record, committed_at=event_time).duplicate

    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        paper_liquidation_cost_policy=_cost_policy(),
        paper_valuation_maximum_age=timedelta(seconds=4),
        market_data_generation_identity=GENERATION_ID,
        paper_market_freshness_policy=_market_policy(),
    )
    recovered = reopened.recover(recovered_at=DomainTime(AT.value + timedelta(seconds=3)))
    assert recovered.paper_initial_risk_baseline is not None
    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert reopened.pending_ingress() == ()


@pytest.mark.parametrize("rehash", [False, True])
def test_prebaseline_aggregate_journal_tampering_blocks_baseline(tmp_path, rehash) -> None:
    from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
    from gridlab.runtime.binance_public import BinanceGenerationStarted
    from test_ticket108_process_next_canonical_orders import _later_aggregate_trade_record

    runtime, _, _, context, _ = _configured_runtime(tmp_path / "paper-trade-tamper.sqlite")
    _commit_allocation(runtime, context)
    event_time = DomainTime(AT.value + timedelta(milliseconds=500))
    record = _later_aggregate_trade_record(
        generation=_generation(), policy=_market_policy(), price="100", event_time=event_time
    )
    ingress = BinancePublicMarketDataRuntimeIngress(runtime, policy_identity=MARKET_POLICY_ID)
    ingress.bind_generation(BinanceGenerationStarted(record.generation))
    assert ingress.admit(record, committed_at=event_time).admitted
    assert runtime.process_next(committed_at=event_time) is not None
    with runtime._connect() as connection:
        sequence, payload = connection.execute(
            "SELECT processing_sequence, transition_json FROM runtime_journal "
            "WHERE transition_json IS NOT NULL ORDER BY processing_sequence DESC LIMIT 1"
        ).fetchone()
        transition = json.loads(payload)
        if rehash:
            transition["unexpected"] = "tampered"
            connection.execute(
                "UPDATE runtime_journal SET transition_json = ?, transition_fingerprint = ? "
                "WHERE processing_sequence = ?",
                (
                    json.dumps(transition),
                    content_identity("paper-fill-transaction-transition/v1", transition),
                    sequence,
                ),
            )
        else:
            transition["snapshot_identity"] = "sha256:tampered"
            connection.execute(
                "UPDATE runtime_journal SET transition_json = ? WHERE processing_sequence = ?",
                (json.dumps(transition), sequence),
            )
    _admit_depth(runtime)
    with pytest.raises(ValueError, match="aggregate journal"):
        runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))
    assert runtime.projection().paper_initial_risk_baseline is None


def test_non_aggregate_market_observation_does_not_freeze_order_admission(tmp_path) -> None:
    runtime, _, _, context, _ = _configured_runtime(tmp_path / "paper-non-aggregate-safety.sqlite")
    _commit_allocation(runtime, context)
    _admit_depth(runtime)
    baseline_entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))
    assert baseline_entry is not None
    assert runtime.projection().paper_initial_risk_baseline is not None

    with runtime._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        operating = replace(
            runtime._projection(connection),
            runtime_phase=RuntimePhase.OPERATING,
            safety_posture=SafetyPosture.NORMAL,
            decision_readiness=DecisionReadiness.READY,
            dispatch_interlock_active=False,
        )
        runtime._write_projection(connection, operating)
        connection.commit()

    next_depth = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(seconds=2, milliseconds=500)),
        received_time=DomainTime(AT.value + timedelta(seconds=2, milliseconds=600)),
        source_sequence=1003,
    )
    receipt = runtime.admit_transport_observation(
        next_depth,
        committed_at=DomainTime(AT.value + timedelta(seconds=2, milliseconds=700)),
    )
    assert receipt.admitted

    entry = runtime.process_next(
        committed_at=DomainTime(AT.value + timedelta(seconds=2, milliseconds=800))
    )

    assert entry is not None
    assert runtime.projection().runtime_phase is RuntimePhase.OPERATING
    assert runtime.projection().safety_posture is SafetyPosture.NORMAL
    assert not runtime.projection().dispatch_interlock_active
    with runtime._connect() as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM runtime_journal "
                "WHERE json_extract(transition_json, '$.kind') = 'paper-canonical-order-decision/v1'"
            ).fetchone()[0]
            == 0
        )


def test_market_ingress_and_runtime_batches_preserve_order_and_durable_rows(tmp_path) -> None:
    runtime, _, _, context, _ = _configured_runtime(tmp_path / "paper-market-batch.sqlite")
    _commit_allocation(runtime, context)
    first = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(seconds=1)),
        received_time=DomainTime(AT.value + timedelta(seconds=1, milliseconds=20)),
        source_sequence=1003,
    )
    second = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(seconds=1, milliseconds=100)),
        received_time=DomainTime(AT.value + timedelta(seconds=1, milliseconds=120)),
        source_sequence=1004,
    )
    admission_times = iter(
        (
            DomainTime(AT.value + timedelta(seconds=1, milliseconds=30)),
            DomainTime(AT.value + timedelta(seconds=1, milliseconds=130)),
        )
    )

    receipts = runtime.admit_transport_observation_batch(
        (first, second), clock=lambda: next(admission_times)
    )

    assert [receipt.admitted for receipt in receipts] == [True, True]
    assert receipts[0].ingress_sequence < receipts[1].ingress_sequence
    commit_times = iter(
        (
            DomainTime(AT.value + timedelta(seconds=2)),
            DomainTime(AT.value + timedelta(seconds=2, milliseconds=100)),
        )
    )
    entries = runtime.process_next_batch(max_items=2, clock=lambda: next(commit_times))

    assert [entry.ingress_sequence for entry in entries] == [
        receipts[0].ingress_sequence,
        receipts[1].ingress_sequence,
    ]
    with runtime._connect() as connection:
        rows = connection.execute(
            "SELECT processed, processing_sequence FROM runtime_ingress "
            "WHERE ingress_sequence IN (?, ?) ORDER BY ingress_sequence",
            (receipts[0].ingress_sequence, receipts[1].ingress_sequence),
        ).fetchall()
    assert [tuple(row) for row in rows] == [(1, 2), (1, 3)]


def test_market_ingress_batch_conflict_rolls_back_the_admitted_prefix(tmp_path) -> None:
    runtime, _, _, context, _ = _configured_runtime(tmp_path / "paper-market-batch-conflict.sqlite")
    _commit_allocation(runtime, context)
    first = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(seconds=1)),
        received_time=DomainTime(AT.value + timedelta(seconds=1, milliseconds=20)),
        source_sequence=1003,
    )
    conflicting = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(seconds=1, milliseconds=1)),
        received_time=DomainTime(AT.value + timedelta(seconds=1, milliseconds=20)),
        source_sequence=1003,
    )

    with pytest.raises(ValueError, match="identity conflicts"):
        runtime.admit_transport_observation_batch(
            (first, conflicting), clock=lambda: DomainTime(AT.value + timedelta(seconds=2))
        )

    assert runtime.pending_ingress() == ()


def test_runtime_processing_batch_rolls_back_as_one_recovery_unit(tmp_path, monkeypatch) -> None:
    path = tmp_path / "paper-market-batch-crash.sqlite"
    runtime, seed, profile, context, execution_policy = _configured_runtime(path)
    _commit_allocation(runtime, context)
    first = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(seconds=1)),
        received_time=DomainTime(AT.value + timedelta(seconds=1, milliseconds=20)),
        source_sequence=1003,
    )
    second = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(seconds=1, milliseconds=100)),
        received_time=DomainTime(AT.value + timedelta(seconds=1, milliseconds=120)),
        source_sequence=1004,
    )
    receipts = runtime.admit_transport_observation_batch(
        (first, second), clock=lambda: DomainTime(AT.value + timedelta(seconds=1, milliseconds=200))
    )
    allocation_before = runtime.allocation_projection().fingerprint
    with runtime._connect() as connection:
        evidence_before = connection.execute("SELECT * FROM paper_current_evidence").fetchone()
    original_process_next = runtime.process_next
    calls = 0

    def fail_second_process(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected second-item batch crash")
        return original_process_next(**kwargs)

    monkeypatch.setattr(runtime, "process_next", fail_second_process)
    with pytest.raises(RuntimeError, match="second-item batch crash"):
        runtime.process_next_batch(
            max_items=2,
            clock=lambda: DomainTime(AT.value + timedelta(seconds=2)),
        )
    monkeypatch.undo()

    with runtime._connect() as connection:
        rows = connection.execute(
            "SELECT processed FROM runtime_ingress "
            "WHERE ingress_sequence IN (?, ?) ORDER BY ingress_sequence",
            (receipts[0].ingress_sequence, receipts[1].ingress_sequence),
        ).fetchall()
        assert [int(row[0]) for row in rows] == [0, 0]
        assert connection.execute("SELECT COUNT(*) FROM runtime_journal").fetchone()[0] == 1
        assert (
            connection.execute("SELECT * FROM paper_current_evidence").fetchone() == evidence_before
        )

    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        paper_liquidation_cost_policy=_cost_policy(),
        paper_valuation_maximum_age=timedelta(seconds=4),
        market_data_generation_identity=GENERATION_ID,
        paper_market_freshness_policy=_market_policy(),
    )
    recovered = reopened.recover(recovered_at=DomainTime(AT.value + timedelta(seconds=3)))
    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert reopened.pending_ingress() == ()
    assert reopened.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=4))) is None
    assert reopened.allocation_projection().fingerprint == allocation_before
    with reopened._connect() as connection:
        recovered_rows = connection.execute(
            "SELECT processed FROM runtime_ingress "
            "WHERE ingress_sequence IN (?, ?) ORDER BY ingress_sequence",
            (receipts[0].ingress_sequence, receipts[1].ingress_sequence),
        ).fetchall()
        assert [int(row[0]) for row in recovered_rows] == [1, 1]
        assert connection.execute("SELECT COUNT(*) FROM runtime_outbox").fetchone()[0] == 0


def test_initial_risk_baseline_accepts_future_exchange_time_within_market_policy(tmp_path) -> None:
    runtime, _, _, context, _ = _configured_runtime(tmp_path / "paper-risk-future-time.sqlite")
    _commit_allocation(runtime, context)
    item = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(milliseconds=200)),
        received_time=DomainTime(AT.value + timedelta(milliseconds=100)),
    )
    receipt = runtime.admit_transport_observation(
        item,
        committed_at=DomainTime(AT.value + timedelta(milliseconds=120)),
    )
    assert receipt.admitted

    entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(milliseconds=150)))

    assert entry is not None
    assert entry.transition_payload["kind"] == "paper-initial-risk-baseline/v1"
    assert runtime.projection().paper_initial_risk_baseline is not None


def test_initial_risk_baseline_refuses_future_exchange_time_beyond_market_policy(tmp_path) -> None:
    runtime, _, _, context, _ = _configured_runtime(
        tmp_path / "paper-risk-future-time-refused.sqlite"
    )
    _commit_allocation(runtime, context)
    item = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(milliseconds=1700)),
        received_time=DomainTime(AT.value + timedelta(milliseconds=100)),
    )
    receipt = runtime.admit_transport_observation(
        item,
        committed_at=DomainTime(AT.value + timedelta(milliseconds=120)),
    )
    assert receipt.admitted

    entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(milliseconds=150)))

    assert entry is not None
    assert entry.transition_payload["kind"] == "paper-initial-risk-baseline-refused/v1"
    assert entry.transition_payload["reason_code"] == "depth_event_future_skew_exceeded"
    assert runtime.projection().paper_initial_risk_baseline is None


def test_initial_risk_baseline_rolls_back_with_projection_crash(tmp_path) -> None:
    runtime, _, _, context, _ = _configured_runtime(tmp_path / "paper-risk-rollback.sqlite")
    _commit_allocation(runtime, context)
    prior = runtime.projection()
    _admit_depth(runtime)

    with pytest.raises(RuntimeError, match="injected crash"):
        runtime.process_next(
            committed_at=DomainTime(AT.value + timedelta(seconds=2)),
            crash_after=RuntimeCrashBoundary.PROJECTION_UPDATED,
        )

    assert runtime.projection().paper_initial_risk_baseline is None
    assert runtime.projection().processing_sequence == prior.processing_sequence
    assert len(runtime.pending_ingress()) == 1
    with sqlite3.connect(runtime._path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM runtime_journal").fetchone()[0] == 1

    entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))
    assert entry is not None
    assert runtime.projection().paper_initial_risk_baseline is not None


def test_stale_depth_is_journaled_frozen_and_does_not_block_later_fresh_depth(tmp_path) -> None:
    runtime, _, _, context, _ = _configured_runtime(
        tmp_path / "paper-risk-stale.sqlite", maximum_age=timedelta(seconds=2)
    )
    _commit_allocation(runtime, context)
    prior_allocation = runtime.allocation_projection()
    stale_item, stale_receipt = _admit_depth(runtime)

    stale_entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=8)))
    assert stale_entry is not None
    assert stale_entry.transition_payload["kind"] == "paper-initial-risk-baseline-refused/v1"
    assert stale_entry.transition_payload["reason_code"] == "depth_observation_stale"
    assert runtime.projection().paper_initial_risk_baseline is None
    assert runtime.projection().runtime_phase.value == "FROZEN_READY"
    assert runtime.projection().safety_posture.value == "FROZEN"
    assert runtime.projection().dispatch_interlock_active
    assert runtime.allocation_projection().fingerprint == prior_allocation.fingerprint
    with sqlite3.connect(runtime._path) as connection:
        (processed,) = connection.execute(
            "SELECT processed FROM runtime_ingress WHERE ingress_sequence = ?",
            (stale_receipt.ingress_sequence,),
        ).fetchone()
        (transition_json,) = connection.execute(
            "SELECT transition_json FROM runtime_journal WHERE ingress_sequence = ?",
            (stale_receipt.ingress_sequence,),
        ).fetchone()
    assert processed == 1
    assert json.loads(transition_json)["source_event_identity"] == stale_item.event.event_id

    fresh_item = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(seconds=7)),
        received_time=DomainTime(AT.value + timedelta(seconds=7, milliseconds=100)),
    )
    receipt = runtime.admit_transport_observation(
        fresh_item,
        committed_at=DomainTime(AT.value + timedelta(seconds=7, milliseconds=200)),
    )
    assert receipt.admitted
    fresh_entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=8)))
    assert fresh_entry is not None
    assert fresh_entry.transition_payload["kind"] == "paper-initial-risk-baseline/v1"
    assert runtime.projection().paper_initial_risk_baseline is not None
    assert runtime.projection().dispatch_interlock_active
    assert runtime.pending_ingress() == ()


def test_recovery_processes_stale_depth_refusal_then_fresh_baseline_in_fifo_order(tmp_path) -> None:
    path = tmp_path / "paper-risk-stale-recovery.sqlite"
    runtime, seed, profile, context, execution_policy = _configured_runtime(
        path, maximum_age=timedelta(seconds=2)
    )
    _commit_allocation(runtime, context)
    _, stale_receipt = _admit_depth(runtime)
    fresh_item = _depth_item_at(
        event_time=DomainTime(AT.value + timedelta(seconds=7)),
        received_time=DomainTime(AT.value + timedelta(seconds=7, milliseconds=100)),
    )
    fresh_receipt = runtime.admit_transport_observation(
        fresh_item,
        committed_at=DomainTime(AT.value + timedelta(seconds=7, milliseconds=200)),
    )
    assert fresh_receipt.admitted

    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        paper_liquidation_cost_policy=_cost_policy(),
        paper_valuation_maximum_age=timedelta(seconds=2),
        market_data_generation_identity=GENERATION_ID,
        paper_market_freshness_policy=_market_policy(),
    )
    recovered = reopened.recover(recovered_at=DomainTime(AT.value + timedelta(seconds=8)))
    assert recovered.paper_initial_risk_baseline is not None
    assert recovered.dispatch_interlock_active
    assert recovered.runtime_phase.value == "FROZEN_READY"
    assert reopened.pending_ingress() == ()
    with sqlite3.connect(path) as connection:
        transitions = connection.execute(
            "SELECT ingress_sequence, transition_json FROM runtime_journal "
            "WHERE ingress_sequence IN (?, ?) ORDER BY ingress_sequence",
            (stale_receipt.ingress_sequence, fresh_receipt.ingress_sequence),
        ).fetchall()
    assert [row[0] for row in transitions] == [
        stale_receipt.ingress_sequence,
        fresh_receipt.ingress_sequence,
    ]
    assert json.loads(transitions[0][1])["reason_code"] == "depth_observation_stale"
    assert json.loads(transitions[1][1])["kind"] == "paper-initial-risk-baseline/v1"


def test_initial_risk_baseline_refuses_corrupt_snapshot_and_wrong_policy(tmp_path) -> None:
    runtime, _, _, context, _ = _configured_runtime(tmp_path / "paper-risk-source.sqlite")
    _commit_allocation(runtime, context)
    good_item, _ = _admit_depth(runtime)
    forged_payload = good_item.event.payload
    forged_payload["market_data_policy_identity"] = f"sha256:{'f' * 64}"
    forged_event = CanonicalEvent.create(
        schema=good_item.event.schema,
        source=good_item.event.source,
        source_event_key=good_item.event.source_event_key,
        source_sequence=good_item.event.source_sequence,
        event_time=good_item.event.event_time,
        received_time=good_item.event.received_time,
        correlation_id=good_item.event.correlation_id,
        causation_id=good_item.event.causation_id,
        payload=forged_payload,
    )
    from dataclasses import replace as dataclass_replace

    forged_item = dataclass_replace(good_item, event=forged_event)
    with sqlite3.connect(runtime._path) as connection:
        encoded = json.dumps(
            _encode_ingress_item(forged_item),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        connection.execute(
            "UPDATE runtime_ingress SET item_id = ?, item_json = ? WHERE item_id = ?",
            (forged_item.item_id, encoded, good_item.item_id),
        )
    with pytest.raises(ValueError, match="run-bound policy and source"):
        runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))
    assert runtime.projection().paper_initial_risk_baseline is None

    # A row-valid but corrupt snapshot still cannot seed an initial baseline.
    runtime2, _, _, context2, _ = _configured_runtime(tmp_path / "paper-risk-snapshot.sqlite")
    _commit_allocation(runtime2, context2)
    _admit_depth(runtime2)
    with sqlite3.connect(runtime2._path) as connection:
        connection.execute(
            "UPDATE engineering_paper_snapshots SET payload = '{}' WHERE run_id = ?",
            (context2.run_id,),
        )
    with pytest.raises(PaperSnapshotStoreError):
        runtime2.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))
    assert runtime2.projection().paper_initial_risk_baseline is None


def test_initial_risk_baseline_refuses_unjournaled_rehashed_snapshot_state(tmp_path) -> None:
    from gridlab.runtime.paper_snapshot_codec import decode_snapshot, encode_snapshot

    runtime, _, _, context, _ = _configured_runtime(tmp_path / "paper-risk-unjournaled.sqlite")
    _commit_allocation(runtime, context)
    with runtime._connect() as connection:
        payload = connection.execute(
            "SELECT payload FROM engineering_paper_snapshots WHERE run_id = ?", (context.run_id,)
        ).fetchone()[0]
        tampered = replace(decode_snapshot(payload), last_event_key="unjournaled")
        encoded = encode_snapshot(tampered)
        connection.execute(
            "UPDATE engineering_paper_snapshots SET payload = ?, snapshot_identity = ? "
            "WHERE run_id = ?",
            (encoded, json.loads(encoded)["identity"], context.run_id),
        )
    _admit_depth(runtime)
    entry = runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))
    assert entry.transition_payload["kind"] == "paper-initial-risk-baseline-refused/v1"
    assert entry.transition_payload["reason_code"] == "opening_snapshot_changed"
    assert runtime.projection().paper_initial_risk_baseline is None


def test_initial_risk_baseline_projection_tampering_fails_on_reopen(tmp_path) -> None:
    path = tmp_path / "paper-risk-projection-tamper.sqlite"
    runtime, seed, profile, context, execution_policy = _configured_runtime(path)
    _commit_allocation(runtime, context)
    _admit_depth(runtime)
    runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))
    with sqlite3.connect(path) as connection:
        projection_json = connection.execute(
            "SELECT projection_json FROM runtime_projection WHERE singleton = 1"
        ).fetchone()[0]
        payload = json.loads(projection_json)
        payload["paper_initial_risk_baseline"]["conservative_equity"]["value"] = "1"
        connection.execute(
            "UPDATE runtime_projection SET projection_json = ? WHERE singleton = 1",
            (json.dumps(payload, sort_keys=True, separators=(",", ":")),),
        )

    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        paper_liquidation_cost_policy=_cost_policy(),
        paper_valuation_maximum_age=timedelta(seconds=4),
        market_data_generation_identity=GENERATION_ID,
        paper_market_freshness_policy=_market_policy(),
    )
    with pytest.raises(ValueError, match="initial, daily, and high-water"):
        reopened.projection()


def test_initial_risk_baseline_journal_transition_tampering_fails_on_reopen(tmp_path) -> None:
    path = tmp_path / "paper-risk-journal-tamper.sqlite"
    runtime, seed, profile, context, execution_policy = _configured_runtime(path)
    _commit_allocation(runtime, context)
    _admit_depth(runtime)
    runtime.process_next(committed_at=DomainTime(AT.value + timedelta(seconds=2)))
    baseline = runtime.projection().paper_initial_risk_baseline
    assert baseline is not None
    with sqlite3.connect(path) as connection:
        transition_json = connection.execute(
            "SELECT transition_json FROM runtime_journal WHERE processing_sequence = ?",
            (baseline.processing_sequence,),
        ).fetchone()[0]
        transition = json.loads(transition_json)
        transition["source_fingerprint"] = f"sha256:{'f' * 64}"
        connection.execute(
            "UPDATE runtime_journal SET transition_json = ? WHERE processing_sequence = ?",
            (
                json.dumps(transition, sort_keys=True, separators=(",", ":")),
                baseline.processing_sequence,
            ),
        )

    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=execution_policy,
        paper_liquidation_cost_policy=_cost_policy(),
        paper_valuation_maximum_age=timedelta(seconds=4),
        market_data_generation_identity=GENERATION_ID,
        paper_market_freshness_policy=_market_policy(),
    )
    with pytest.raises(ValueError, match="journal transition identity"):
        reopened.projection()
