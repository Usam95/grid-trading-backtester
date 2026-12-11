from __future__ import annotations

import sqlite3
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import CanonicalEvent
from gridlab.canonical.events import DomainTime
from gridlab.canonical.values import ExactDecimal
from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime
from gridlab.runtime.isolated import _encode_ingress_item
from gridlab.runtime.market_data import MarketDataGeneration
from gridlab.runtime.paper_safety_inputs import PaperLiquidationCostPolicyV1
from test_ticket21_online_runtime import (
    depth_derived_bbo_item,
    engineering_profile,
    engineering_run_context,
    ingress_policy,
    runtime_seed,
)


def _generation(identity: str) -> MarketDataGeneration:
    return MarketDataGeneration(
        schema_version="market-data-generation/v1",
        source_name="binance-public",
        endpoint="wss://stream.binance.com:9443/ws",
        subscriptions=("btceur@depth@100ms",),
        source_identity=identity,
        predecessor_identity=None,
        continuity="new",
        closure_reason=None,
        started_at=DomainTime(datetime(2025, 1, 2, 8, 0, tzinfo=timezone.utc)),
        ended_at=None,
    )


def _liquidation_policy(*, fee_rate: str = "0.001") -> PaperLiquidationCostPolicyV1:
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


def test_paper_valuation_policy_is_explicit_persisted_and_reopen_bound(tmp_path) -> None:
    seed = runtime_seed()
    seed = replace(seed, environment="ENGINEERING_PAPER")
    profile = engineering_profile()
    context = engineering_run_context(profile, seed.run_id)
    path = tmp_path / "paper-valuation-policy.sqlite"
    policy = _liquidation_policy()
    SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        paper_liquidation_cost_policy=policy,
        paper_valuation_maximum_age=timedelta(seconds=4),
        market_data_generation_identity="sha256:market-generation",
    )

    with sqlite3.connect(path) as connection:
        payload, identity = connection.execute(
            "SELECT paper_valuation_policy_json, paper_valuation_policy_identity "
            "FROM runtime_metadata WHERE singleton = 1"
        ).fetchone()
    assert policy.policy_identity in payload
    assert identity == content_identity(
        "engineering-paper-valuation-policy-binding/v1",
        json.loads(payload),
    )

    SQLiteModeIsolatedRuntime(
        path,
        seed=seed,
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        engineering_run_context=context,
        paper_liquidation_cost_policy=policy,
        paper_valuation_maximum_age=timedelta(seconds=4),
        market_data_generation_identity="sha256:market-generation",
    )
    with pytest.raises(ValueError, match="Paper valuation policy"):
        SQLiteModeIsolatedRuntime(
            path,
            seed=seed,
            ingress_policy=ingress_policy(),
            engineering_profile=profile,
            engineering_run_context=context,
            paper_liquidation_cost_policy=policy,
            paper_valuation_maximum_age=timedelta(seconds=5),
            market_data_generation_identity="sha256:market-generation",
        )
    with pytest.raises(ValueError, match="Paper valuation policy"):
        SQLiteModeIsolatedRuntime(
            path,
            seed=seed,
            ingress_policy=ingress_policy(),
            engineering_profile=profile,
            engineering_run_context=context,
            paper_liquidation_cost_policy=_liquidation_policy(fee_rate="0.003"),
            paper_valuation_maximum_age=timedelta(seconds=4),
            market_data_generation_identity="sha256:market-generation",
        )


def test_depth_bbo_admission_rejects_forged_market_policy_identity(tmp_path) -> None:
    generation_identity = "sha256:market-generation"
    profile = engineering_profile()
    item = depth_derived_bbo_item(generation=_generation(generation_identity))
    payload = item.event.payload
    payload["market_data_policy_identity"] = "sha256:forged-policy"
    event = CanonicalEvent.create(
        schema=item.event.schema,
        source=item.event.source,
        source_event_key=item.event.source_event_key,
        source_sequence=item.event.source_sequence,
        event_time=item.event.event_time,
        received_time=item.event.received_time,
        correlation_id=item.event.correlation_id,
        causation_id=item.event.causation_id,
        payload=payload,
    )
    forged_item = replace(item, event=event)
    runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "forged-depth-policy.sqlite",
        seed=runtime_seed(),
        ingress_policy=ingress_policy(),
        engineering_profile=profile,
        market_data_generation_identity=generation_identity,
    )
    with pytest.raises(ValueError, match="run-bound policy and source"):
        runtime.admit_transport_observation(forged_item, committed_at=event.received_time)

    receipt = runtime.admit_transport_observation(item, committed_at=item.event.received_time)
    assert receipt.admitted
    forged_json = json.dumps(
        _encode_ingress_item(forged_item),
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    with sqlite3.connect(runtime._path) as connection:
        connection.execute(
            "UPDATE runtime_ingress SET item_id = ?, item_json = ? WHERE ingress_sequence = ?",
            (forged_item.item_id, forged_json, receipt.ingress_sequence),
        )
    with pytest.raises(ValueError, match="run-bound policy and source"):
        runtime.process_next(committed_at=item.event.received_time)
