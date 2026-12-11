from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BinanceAggregateTradeReconciliationPolicy,
    BinanceHttpResponse,
)
from gridlab.runtime.binance_safety_source import (
    BinanceSafetySourceCollector,
    BinanceSafetySourcePolicyV1,
)
from gridlab.runtime.isolated import (
    RuntimePhase,
    SQLiteModeIsolatedRuntime,
    _encode_ingress_item,
    _decode_ingress_item,
)
from gridlab.runtime.market_data import MarketDataGeneration
from test_ticket21_online_runtime import (
    engineering_profile,
    engineering_run_context,
    ingress_policy,
    market_trade_item,
    runtime_seed,
)


NOW = DomainTime(datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc))


class FakeTransport:
    def __init__(self) -> None:
        self.responses = {
            "/api/v3/time": f'{{"serverTime":{int(NOW.value.timestamp() * 1000)}}}'.encode(),
            "/api/v3/exchangeInfo?symbol=BTCEUR": (
                b'{"symbols":[{"symbol":"BTCEUR","status":"TRADING",'
                b'"baseAsset":"BTC","quoteAsset":"EUR","filters":['
                b'{"filterType":"PRICE_FILTER","tickSize":"0.01"},'
                b'{"filterType":"LOT_SIZE","stepSize":"0.0001"}]}]}'
            ),
        }

    def get(
        self, *, path: str, timeout_seconds: float, max_response_bytes: int
    ) -> BinanceHttpResponse:
        return BinanceHttpResponse(200, {}, self.responses[path])


class FakeClock:
    def __call__(self) -> DomainTime:
        return NOW


def _generation() -> MarketDataGeneration:
    return MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://stream.binance.com:9443/ws",
        subscriptions=("btceur@aggTrade",),
        source_identity="sha256:initial-generation",
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=NOW,
        ended_at=None,
    )


def _market_policy() -> BinanceAggregateTradeReconciliationPolicy:
    return BinanceAggregateTradeReconciliationPolicy(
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


def _runtime(
    path,
    policy: BinanceSafetySourcePolicyV1,
    market_policy: BinanceAggregateTradeReconciliationPolicy | None = None,
) -> SQLiteModeIsolatedRuntime:
    seed = runtime_seed()
    selected_market_policy = market_policy or _market_policy()
    profile = engineering_profile(market_data_policy_identity=selected_market_policy.identity)
    return SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=engineering_run_context(profile, seed.run_id),
        engineering_safety_source_policy=policy,
        market_data_generation_identity="sha256:initial-generation",
        paper_market_freshness_policy=selected_market_policy,
    )


def test_safety_evidence_is_run_bound_deduplicated_and_journaled_without_economic_effects(
    tmp_path,
) -> None:
    policy = BinanceSafetySourcePolicyV1(1.5, 4096, timedelta(seconds=2), timedelta(seconds=5))
    source = BinanceSafetySourceCollector(
        transport=FakeTransport(), policy=policy, clock=FakeClock()
    )
    generation = _generation()
    path = tmp_path / "safety-evidence.db"
    runtime = _runtime(path, policy)
    market_policy = _market_policy()
    assert policy.identity != market_policy.identity
    runtime.require_market_data_identity(policy_identity=market_policy.identity)
    with pytest.raises(ValueError, match="market-data policy identity"):
        runtime.require_market_data_identity(policy_identity=policy.identity)
    before = runtime.projection()

    server_time = source.collect_server_time()
    exchange_info = source.collect_exchange_info(symbol="BTCEUR")
    first = runtime.admit_binance_safety_source_evidence(
        server_time,
        generation=generation,
        committed_at=DomainTime(NOW.value + timedelta(seconds=1)),
    )
    assert first.admitted and not first.duplicate
    assert runtime.admit_binance_safety_source_evidence(
        server_time,
        generation=generation,
        committed_at=DomainTime(NOW.value + timedelta(seconds=1)),
    ).duplicate
    second = runtime.admit_binance_safety_source_evidence(
        exchange_info,
        generation=generation,
        committed_at=DomainTime(NOW.value + timedelta(seconds=1)),
    )
    assert second.admitted and not second.duplicate
    assert first.item_id != second.item_id
    assert runtime.pending_ingress()[0].safety_source_evidence == server_time

    assert (
        runtime.process_next(committed_at=DomainTime(NOW.value + timedelta(seconds=1))) is not None
    )
    assert (
        runtime.process_next(committed_at=DomainTime(NOW.value + timedelta(seconds=1))) is not None
    )
    after = runtime.projection()
    assert after.processing_sequence == before.processing_sequence + 2
    assert after.command_states == before.command_states
    assert runtime.allocation_projection().processing_position == 0

    reopened = _runtime(path, policy)
    assert reopened.pending_ingress() == ()
    recovered = reopened.recover(recovered_at=DomainTime(NOW.value + timedelta(seconds=2)))
    assert recovered.runtime_phase is RuntimePhase.FROZEN_READY
    assert reopened.projection().processing_sequence == after.processing_sequence


def test_paper_market_freshness_policy_is_persisted_exactly_and_run_bound(tmp_path) -> None:
    policy = BinanceSafetySourcePolicyV1(1.5, 4096, timedelta(seconds=2), timedelta(seconds=5))
    market_policy = _market_policy()
    path = tmp_path / "persisted-market-policy.db"
    runtime = _runtime(path, policy, market_policy)

    with runtime._connect() as connection:
        row = connection.execute(
            "SELECT paper_market_freshness_policy_json, "
            "paper_market_freshness_policy_identity FROM runtime_metadata WHERE singleton = 1"
        ).fetchone()

    assert row is not None
    payload = json.loads(row[0])
    assert payload["identity"] == market_policy.identity
    assert payload["max_aggregate_event_age_seconds"] == 2.0
    assert payload["max_exchange_future_skew_seconds"] == 0.25
    assert row[1] == market_policy.identity

    seed = runtime_seed()
    profile = engineering_profile(market_data_policy_identity=market_policy.identity)
    context = engineering_run_context(profile, seed.run_id)
    with pytest.raises(ValueError, match="Paper market freshness policy"):
        SQLiteModeIsolatedRuntime(
            path,
            seed=seed,
            ingress_policy=ingress_policy(),
            engineering_profile=profile,
            engineering_run_context=context,
            engineering_safety_source_policy=policy,
            market_data_generation_identity="sha256:initial-generation",
        )


def test_paper_market_freshness_policy_rejects_profile_identity_mismatch(tmp_path) -> None:
    policy = _market_policy()
    with pytest.raises(ValueError, match="profile market-data policy identity"):
        SQLiteModeIsolatedRuntime(
            tmp_path / "mismatched-policy.db",
            seed=runtime_seed(),
            ingress_policy=ingress_policy(),
            engineering_profile=engineering_profile(
                market_data_policy_identity="sha256:wrong-market-policy"
            ),
            engineering_run_context=engineering_run_context(
                engineering_profile(market_data_policy_identity="sha256:wrong-market-policy"),
                runtime_seed().run_id,
            ),
            engineering_safety_source_policy=BinanceSafetySourcePolicyV1(
                1.5, 4096, timedelta(seconds=2), timedelta(seconds=5)
            ),
            market_data_generation_identity="sha256:initial-generation",
            paper_market_freshness_policy=policy,
        )


def test_safety_evidence_codec_rejects_extra_fields_bad_payload_and_wrong_policy(tmp_path) -> None:
    policy = BinanceSafetySourcePolicyV1(1.5, 4096, timedelta(seconds=2), timedelta(seconds=5))
    source = BinanceSafetySourceCollector(
        transport=FakeTransport(), policy=policy, clock=FakeClock()
    )
    evidence = source.collect_server_time()
    runtime = _runtime(tmp_path / "strict-codec.db", policy)
    receipt = runtime.admit_binance_safety_source_evidence(
        evidence,
        generation=_generation(),
        committed_at=DomainTime(NOW.value + timedelta(seconds=1)),
    )
    assert receipt.admitted
    item = runtime.pending_ingress()[0]
    encoded = _encode_ingress_item(item)

    extra_field = json.loads(json.dumps(encoded))
    extra_field["safety_source_evidence"]["unexpected"] = "ignored?"
    with pytest.raises(ValueError, match="codec fields"):
        _decode_ingress_item(extra_field)

    bad_bytes = json.loads(json.dumps(encoded))
    bad_bytes["safety_source_evidence"]["raw_payload_base64"] = "%%%"
    with pytest.raises(ValueError, match="payload encoding"):
        _decode_ingress_item(bad_bytes)

    wrong_policy = BinanceSafetySourcePolicyV1(
        1.5, 4096, timedelta(seconds=3), timedelta(seconds=5)
    )
    mismatched_runtime = _runtime(tmp_path / "wrong-policy.db", wrong_policy)
    with pytest.raises(ValueError, match="policy identity"):
        mismatched_runtime.admit_binance_safety_source_evidence(
            evidence,
            generation=_generation(),
            committed_at=DomainTime(NOW.value + timedelta(seconds=1)),
        )
    configured_policy = BinanceSafetySourcePolicyV1(
        1.5, 4096, timedelta(seconds=2), timedelta(seconds=6)
    )
    with pytest.raises(ValueError, match="safety source policy"):
        _runtime(tmp_path / "strict-codec.db", configured_policy)
    assert evidence.payload_sha256 == hashlib.sha256(evidence.raw_payload).hexdigest()


def test_safety_evidence_cannot_be_attached_to_market_ingress_and_event_must_match(
    tmp_path,
) -> None:
    policy = BinanceSafetySourcePolicyV1(1.5, 4096, timedelta(seconds=2), timedelta(seconds=5))
    source = BinanceSafetySourceCollector(
        transport=FakeTransport(), policy=policy, clock=FakeClock()
    )
    evidence = source.collect_server_time()
    with pytest.raises(ValueError, match="only Binance safety ingress"):
        replace(market_trade_item(), safety_source_evidence=evidence)

    runtime = _runtime(tmp_path / "forged-event.db", policy)
    generation = _generation()
    valid = runtime.admit_binance_safety_source_evidence(
        evidence, generation=generation, committed_at=DomainTime(NOW.value + timedelta(seconds=1))
    )
    assert valid.admitted
    item = runtime.pending_ingress()[0]
    forged_event = type(item.event).create(
        schema=item.event.schema,
        source=item.event.source,
        source_event_key=item.event.source_event_key,
        source_sequence=item.event.source_sequence,
        event_time=item.event.event_time,
        received_time=item.event.received_time,
        correlation_id=item.event.correlation_id,
        causation_id=item.event.causation_id,
        payload={**item.event.payload, "payload_sha256": "0" * 64},
    )
    forged = replace(item, event=forged_event)
    with pytest.raises(ValueError, match="event payload does not match"):
        runtime.admit_transport_observation(
            forged, committed_at=DomainTime(NOW.value + timedelta(seconds=1))
        )
