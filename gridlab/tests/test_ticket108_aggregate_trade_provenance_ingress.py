from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from dataclasses import replace

import pytest

from gridlab.canonical._identity import content_identity, identity_payload
from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.binance_public import (
    BINANCE_AGGREGATE_TRADES_REST_ENDPOINT,
    BinanceAggregateTradeObservationRecord,
    BinanceAggregateTradeRestObservation,
    BinanceGenerationStarted,
)
from gridlab.runtime.engineering_profile import EngineeringPaperProfile
from gridlab.runtime.market_data import MarketAggregateTrade, MarketDataGeneration
from gridlab.runtime import IngressItemKind, RuntimeIngressItem, SQLiteModeIsolatedRuntime

from test_ticket21_online_runtime import ingress_policy, runtime_seed


def _record() -> BinanceAggregateTradeObservationRecord:
    start = DomainTime(datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc))
    received = DomainTime(datetime(2026, 12, 4, 12, 0, 0, 500000, tzinfo=timezone.utc))
    row = json.dumps(
        {
            "a": 23,
            "p": "0.00100",
            "q": "2.00",
            "f": 45,
            "l": 46,
            "T": 1796385600500,
            "m": True,
            "M": True,
        },
        separators=(",", ":"),
    )
    page_hash = hashlib.sha256(b'[{"a":23}]').hexdigest()
    request_id = content_identity(
        "binance-aggregate-trade-rest-request/v1",
        {
            "endpoint": BINANCE_AGGREGATE_TRADES_REST_ENDPOINT,
            "symbol": "BTCEUR",
            "requested_from_id": 23,
            "limit": 10,
            "request_started_at": start,
        },
    )
    page_id = content_identity(
        "binance-aggregate-trade-rest-page/v1",
        {
            "request_identity": request_id,
            "response_received_at": received,
            "request_duration_seconds": 0.5,
            "source_payload_sha256": page_hash,
        },
    )
    trade = MarketAggregateTrade(
        schema_version="market-aggregate-trade/v1",
        source_event_key="BTCEUR@aggTrade:23",
        source_sequence=23,
        symbol="BTCEUR",
        aggregate_id=23,
        first_trade_id=45,
        last_trade_id=46,
        trade_time=received,
        received_time=received,
        price="0.00100",
        quantity="2.00",
        buyer_is_maker=True,
        is_best_match=True,
    )
    observation = BinanceAggregateTradeRestObservation(
        schema_version="binance-aggregate-trade-rest-observation/v2",
        aggregate_trade=trade,
        request_identity=request_id,
        page_identity=page_id,
        page_position=0,
        endpoint=BINANCE_AGGREGATE_TRADES_REST_ENDPOINT,
        requested_from_id=23,
        limit=10,
        request_started_at=start,
        response_received_at=received,
        request_duration_seconds=0.5,
        source_row_payload=row,
        source_row_payload_sha256=hashlib.sha256(row.encode()).hexdigest(),
        page_source_payload_sha256=page_hash,
    )
    generation = MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://stream.binance.com:9443/ws",
        subscriptions=("btceur@aggTrade",),
        source_identity="sha256:" + "a" * 64,
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=start,
        ended_at=None,
    )
    return BinanceAggregateTradeObservationRecord(
        generation=generation,
        policy_identity="sha256:" + "b" * 64,
        observation=observation,
    )


def test_aggregate_identity_preserves_existing_canonical_bytes() -> None:
    class CustomString(str):
        def identity_payload(self):
            return {"custom": str(self)}

    assert content_identity("ticket108-identity-equivalence/v1", _record()) == (
        "sha256:91c71ae98c54f8f8b41ead2e594c7b0067e7095e8ba3ac01e273b91000746548"
    )
    assert identity_payload(CustomString("source")) == {"custom": "source"}


def test_aggregate_trade_ingress_preserves_typed_rest_provenance_after_reopen(tmp_path) -> None:
    record = _record()
    profile = EngineeringPaperProfile(
        strategy_configuration_identity="sha256:strategy",
        source_identity="sha256:source",
        build_identity="sha256:build",
        release_identity="sha256:release",
        simulator_identity="sha256:simulator",
        market_data_policy_identity=record.policy_identity,
    )
    path = tmp_path / "aggregate-ingress.sqlite"
    runtime = SQLiteModeIsolatedRuntime(
        path,
        seed=runtime_seed(),
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        market_data_generation_identity=record.generation.source_identity,
    )
    ingress = BinancePublicMarketDataRuntimeIngress(runtime, policy_identity=record.policy_identity)
    ingress.bind_generation(BinanceGenerationStarted(record.generation))
    receipt = ingress.admit(record, committed_at=record.observation.response_received_at)
    assert receipt.admitted

    reopened = SQLiteModeIsolatedRuntime(
        path,
        seed=runtime_seed(),
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        market_data_generation_identity=record.generation.source_identity,
    )
    pending = reopened.pending_ingress()
    assert len(pending) == 1
    stored = pending[0].aggregate_trade_observation
    assert stored == record
    assert stored.observation.source_row_payload == record.observation.source_row_payload
    assert stored.observation.page_identity == record.observation.page_identity
    assert stored.observation.request_identity == record.observation.request_identity
    assert stored.generation.source_identity == record.generation.source_identity
    assert stored.policy_identity == record.policy_identity

    with pytest.raises(ValueError, match="only market ingress"):
        replace(pending[0], kind=IngressItemKind.ALLOCATION_COMMITMENT)

    changed_row = record.observation.source_row_payload.replace('"p":"0.00100"', '"p":"0.00999"')
    mismatched = BinanceAggregateTradeObservationRecord(
        generation=record.generation,
        policy_identity=record.policy_identity,
        observation=record.observation.__class__(
            **{
                **{
                    name: getattr(record.observation, name)
                    for name in record.observation.__dataclass_fields__
                },
                "source_row_payload": changed_row,
                "source_row_payload_sha256": hashlib.sha256(changed_row.encode()).hexdigest(),
            }
        ),
    )
    with pytest.raises(ValueError, match="row or request/page identity"):
        ingress.admit(mismatched, committed_at=record.observation.response_received_at)


def test_rest_identified_aggregate_trade_requires_typed_provenance() -> None:
    record = _record()
    rest_event = BinancePublicMarketDataRuntimeIngress._aggregate_trade_event(record)
    with pytest.raises(ValueError, match="requires typed REST provenance"):
        RuntimeIngressItem(
            schema_version="runtime-ingress-item/v2",
            kind=IngressItemKind.MARKET_EVENT,
            event=rest_event,
            market_event=record.observation.aggregate_trade,
            market_data_generation=record.generation,
        )


def test_binance_ingress_batch_preserves_rest_identity_and_deduplicates(tmp_path) -> None:
    record = _record()
    profile = EngineeringPaperProfile(
        strategy_configuration_identity="sha256:strategy",
        source_identity="sha256:source",
        build_identity="sha256:build",
        release_identity="sha256:release",
        simulator_identity="sha256:simulator",
        market_data_policy_identity=record.policy_identity,
    )
    runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "aggregate-ingress-batch.sqlite",
        seed=runtime_seed(),
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        market_data_generation_identity=record.generation.source_identity,
    )
    ingress = BinancePublicMarketDataRuntimeIngress(runtime, policy_identity=record.policy_identity)
    ingress.bind_generation(BinanceGenerationStarted(record.generation))

    receipts = ingress.admit_batch(
        (record, record),
        clock=lambda: record.observation.response_received_at,
    )

    assert [receipt.admitted for receipt in receipts] == [True, False]
    assert [receipt.duplicate for receipt in receipts] == [False, True]
    pending = runtime.pending_ingress()
    assert len(pending) == 1
    assert pending[0].aggregate_trade_observation == record
