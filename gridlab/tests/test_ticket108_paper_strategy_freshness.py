from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
from gridlab.canonical.safety import EvidenceClass, EvidenceCondition
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.engineering_profile import EngineeringPaperProfile
from gridlab.runtime.isolated import (
    BackpressureConsequence,
    BackpressureSnapshot,
    IngressAdmissionReceipt,
    IngressItemKind,
    RuntimeIngressItem,
)
from gridlab.runtime.market_data import DepthDerivedBBOObservation
from gridlab.runtime.paper_launch import _market_policy
from gridlab.runtime.paper_strategy_freshness import derive_strategy_input_freshness

from test_ticket108_aggregate_trade_provenance_ingress import _record
from test_ticket108_binance_public import _aggregate_trade_policy


def _time(offset: float) -> DomainTime:
    return DomainTime(datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc) + timedelta(seconds=offset))


def _backpressure(
    consequence: BackpressureConsequence = BackpressureConsequence.ACCEPT,
) -> BackpressureSnapshot:
    return BackpressureSnapshot(
        schema_version="runtime-backpressure-snapshot/v1",
        pending_items=0,
        pending_bytes=0,
        oldest_age=timedelta(0),
        persistence_latency=timedelta(0),
        freshness=timedelta(0),
        disk_headroom_bytes=1000,
        consequence=consequence,
    )


def _receipt(
    item: RuntimeIngressItem,
    *,
    consequence: BackpressureConsequence = BackpressureConsequence.ACCEPT,
) -> IngressAdmissionReceipt:
    return IngressAdmissionReceipt(
        schema_version="runtime-ingress-admission-receipt/v1",
        admitted=True,
        duplicate=False,
        ingress_sequence=1,
        item_id=item.item_id,
        committed_at=_time(0.8),
        backpressure=_backpressure(consequence),
    )


def _inputs(*, depth_event_offset: float = 0.6, policy=None):
    policy = policy or _aggregate_trade_policy()
    record = replace(_record(), policy_identity=policy.identity)
    generation = record.generation
    aggregate_event = BinancePublicMarketDataRuntimeIngress._aggregate_trade_event(record)
    aggregate_item = RuntimeIngressItem(
        schema_version="runtime-ingress-item/v2",
        kind=IngressItemKind.MARKET_EVENT,
        event=aggregate_event,
        market_event=record.observation.aggregate_trade,
        market_data_generation=generation,
        aggregate_trade_observation=record,
    )
    event_time = _time(depth_event_offset)
    received_time = _time(depth_event_offset + 0.1)
    bbo = DepthDerivedBBOObservation(
        schema_version="market-depth-derived-bbo/v1",
        source_event_key=f"binance-depth-derived-bbo:BTCEUR:{'sha256:' + 'c' * 64}:103",
        source_sequence_scope=f"depth-derived:{'sha256:' + 'c' * 64}",
        source_sequence=103,
        symbol="BTCEUR",
        depth_generation_identity="sha256:" + "c" * 64,
        transport_generation_identity=generation.source_identity,
        snapshot_identity="sha256:" + "d" * 64,
        snapshot_last_update_id=100,
        snapshot_limit=2,
        first_update_id=101,
        final_update_id=103,
        event_time=event_time,
        received_time=received_time,
        bid_price="0.00100",
        bid_quantity="2.00",
        ask_price="0.00110",
        ask_quantity="3.00",
        bid_coverage_bound="0.00090",
        ask_coverage_bound="0.00120",
        coverage_status="WITHIN_INITIAL_SNAPSHOT",
        derivation_rule_version="binance-depth-derived-bbo/v1",
        source_payload_identity="e" * 64,
    )
    depth_event = CanonicalEvent.create(
        schema="binance-spot-depth-derived-bbo/v1",
        source=EventSource(system="binance-public", stream="depth-derived-bbo"),
        source_event_key=bbo.source_event_key,
        source_sequence=bbo.source_sequence,
        event_time=event_time,
        received_time=received_time,
        correlation_id=f"market:{bbo.source_event_key}",
        causation_id=None,
        payload={"market_data_policy_identity": policy.identity},
    )
    depth_item = RuntimeIngressItem(
        schema_version="runtime-ingress-item/v2",
        kind=IngressItemKind.MARKET_EVENT,
        event=depth_event,
        market_event=bbo,
        market_data_generation=generation,
    )
    profile = EngineeringPaperProfile(
        strategy_configuration_identity="sha256:strategy",
        source_identity="sha256:source",
        build_identity="sha256:build",
        release_identity="sha256:release",
        simulator_identity="sha256:simulator",
        market_data_policy_identity=policy.identity,
    )
    run_identity = profile.bind_run(
        run_id="sha256:run",
        market_data_generation_identity=generation.source_identity,
    )
    return (
        aggregate_item,
        _receipt(aggregate_item),
        depth_item,
        _receipt(depth_item),
        profile,
        run_identity,
        policy,
    )


def _derive(inputs, *, decision_time: DomainTime = _time(1.0)):
    aggregate, aggregate_receipt, depth, depth_receipt, profile, run_identity, policy = inputs
    return derive_strategy_input_freshness(
        aggregate_item=aggregate,
        aggregate_receipt=aggregate_receipt,
        depth_item=depth,
        depth_receipt=depth_receipt,
        profile=profile,
        run_identity=run_identity,
        policy=policy,
        decision_time=decision_time,
    )


def test_receipt_bound_run_bound_rest_aggregate_and_depth_are_fresh_strategy_input() -> None:
    evidence = _derive(_inputs())

    assert evidence.evidence_class is EvidenceClass.STRATEGY_INPUT
    assert evidence.condition is EvidenceCondition.HEALTHY
    assert evidence.observed_at == _time(0.5)
    assert evidence.evidence_id.startswith("sha256:")


def test_strategy_input_freshness_rejects_stale_and_future_observations() -> None:
    inputs = _inputs()
    assert _derive(inputs, decision_time=_time(10)).condition is EvidenceCondition.STALE
    assert _derive(inputs, decision_time=_time(0.4)).condition is EvidenceCondition.STALE


def test_paper_freshness_allows_observed_receive_boundary_and_rejects_over_five_seconds() -> None:
    policy = _market_policy()
    inputs = list(_inputs(policy=policy))

    depth_item = inputs[2]
    received_at = _time(0.778797)
    inputs[2] = replace(
        depth_item,
        event=replace(depth_item.event, received_time=received_at),
        market_event=replace(depth_item.market_event, received_time=received_at),
    )
    inputs[3] = replace(inputs[3], item_id=inputs[2].item_id)

    # Match the Azure decision: 4.180577 s event age and 4.001780 s receive
    # age. The five-second receive bound tolerates the measured queue delay.
    assert _derive(tuple(inputs), decision_time=_time(4.780577)).condition is EvidenceCondition.HEALTHY
    # Keep the event-time gate fail-closed after five seconds.
    assert _derive(tuple(inputs), decision_time=_time(5.780577)).condition is EvidenceCondition.STALE


def test_paper_freshness_accepts_captured_cross_stream_skew_within_five_seconds() -> None:
    policy = _market_policy()
    assert policy.max_aggregate_depth_event_skew_seconds == 5.0
    # Pilot23 saw 4.843 s aggregate event age, 4.363 s cross-stream skew,
    # 0.480 s depth event age, and 0.222 s depth receipt age at the decision.
    inputs = list(_inputs(depth_event_offset=4.863, policy=policy))
    depth_item = inputs[2]
    received_at = _time(5.121)
    inputs[2] = replace(
        depth_item,
        event=replace(depth_item.event, received_time=received_at),
        market_event=replace(depth_item.market_event, received_time=received_at),
    )
    inputs[3] = replace(
        inputs[3], item_id=inputs[2].item_id, committed_at=_time(5.33)
    )
    evidence = _derive(inputs, decision_time=_time(5.343))

    assert evidence.condition is EvidenceCondition.HEALTHY


def test_paper_freshness_still_rejects_cross_stream_skew_over_five_seconds() -> None:
    inputs = list(_inputs(depth_event_offset=5.501, policy=_market_policy()))
    inputs[3] = replace(inputs[3], committed_at=_time(5.7))
    evidence = _derive(inputs, decision_time=_time(6.0))

    assert evidence.condition is EvidenceCondition.STALE


def test_paper_freshness_rejects_event_age_over_five_seconds_when_receipt_is_fresh() -> None:
    inputs = list(_inputs(policy=_market_policy()))
    depth_item = inputs[2]
    received_at = _time(1.61)
    inputs[2] = replace(
        depth_item,
        event=replace(depth_item.event, received_time=received_at),
        market_event=replace(depth_item.market_event, received_time=received_at),
    )
    inputs[3] = replace(
        inputs[3], item_id=inputs[2].item_id, committed_at=_time(1.7)
    )

    # Event age is 5.01 s while receipt age is exactly four seconds.
    assert _derive(tuple(inputs), decision_time=_time(5.61)).condition is EvidenceCondition.STALE


def test_declared_ingress_gap_produces_gapped_strategy_input() -> None:
    inputs = list(_inputs())
    inputs[3] = replace(
        inputs[3],
        backpressure=_backpressure(BackpressureConsequence.DECLARE_GAP),
    )

    assert _derive(tuple(inputs)).condition is EvidenceCondition.GAPPED


def test_policy_and_receipt_identity_mismatches_fail_closed() -> None:
    inputs = list(_inputs())
    inputs[4] = replace(inputs[4], market_data_policy_identity="sha256:" + "f" * 64)
    with pytest.raises(ValueError, match="policy"):
        _derive(tuple(inputs))

    inputs = list(_inputs())
    inputs[1] = replace(inputs[1], item_id="sha256:" + "f" * 64)
    with pytest.raises(ValueError, match="does not identify"):
        _derive(tuple(inputs))
