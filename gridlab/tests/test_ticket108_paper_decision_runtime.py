from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.binance_public import (
    BinanceGenerationStarted,
    BinancePublicMarketDataConfig,
    normalize_binance_public_message,
)
from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime, _decode_ingress_item
from test_ticket108_aggregate_trade_provenance_ingress import _record
from test_ticket108_paper_accepted_order_atomic import _setup


def test_runtime_persists_original_ingress_backpressure_with_admitted_event(tmp_path) -> None:
    runtime, _profile, _context, _policy, _command = _setup(
        tmp_path / "persisted-ingress-receipt.sqlite"
    )

    with runtime._connect() as connection:
        row = connection.execute(
            "SELECT backpressure_json FROM runtime_ingress ORDER BY ingress_sequence LIMIT 1"
        ).fetchone()

    assert row is not None
    receipt = json.loads(row[0])
    assert receipt["schema_version"] == "runtime-backpressure-snapshot/v1"
    assert receipt["consequence"] == "ACCEPT"


def test_closed_kline_admits_and_recovers_through_runtime_ingress(tmp_path) -> None:
    runtime, profile, context, _policy, _command = _setup(
        tmp_path / "persisted-kline-ingress.sqlite"
    )
    base_generation = _record().generation
    generation = replace(
        base_generation,
        subscriptions=(f"{context.symbol.lower()}@kline_1m",),
        source_identity="sha256:accepted-order-generation",
    )
    raw = json.dumps(
        {
            "stream": f"{context.symbol.lower()}@kline_1m",
            "data": {
                "e": "kline",
                "E": 1796385600000,
                "s": context.symbol,
                "k": {
                    "t": 1796385540000,
                    "T": 1796385599999,
                    "s": context.symbol,
                    "i": "1m",
                    "o": "2.00",
                    "h": "2.10",
                    "l": "1.90",
                    "c": "2.05",
                    "v": "4.00",
                    "x": True,
                },
            },
        },
        separators=(",", ":"),
    )
    received_at = DomainTime(datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc))
    event = normalize_binance_public_message(
        raw,
        config=BinancePublicMarketDataConfig(symbol=context.symbol, kline_1m_enabled=True),
        received_time=received_at,
        generation_identity=generation.source_identity,
    )
    assert event is not None and event.closed_kline is not None
    ingress = BinancePublicMarketDataRuntimeIngress(
        runtime,
        policy_identity=profile.market_data_policy_identity,
    )
    ingress.bind_generation(BinanceGenerationStarted(generation))

    receipt = ingress.admit_closed_kline(event, committed_at=received_at)
    assert receipt.admitted
    entry = runtime.process_next(committed_at=received_at)
    assert entry is not None
    assert entry.item.market_event == event.closed_kline

    reopened_runtime = SQLiteModeIsolatedRuntime(
        tmp_path / "persisted-kline-ingress.sqlite",
        seed=runtime._seed,
        ingress_policy=runtime._ingress_policy,
        engineering_profile=profile,
        engineering_run_context=context,
        engineering_execution_policy=_policy,
        market_data_generation_identity=generation.source_identity,
    )
    reopened_runtime.recover(recovered_at=received_at)
    with reopened_runtime._connect() as connection:
        row = connection.execute(
            "SELECT item_json FROM runtime_journal ORDER BY processing_sequence DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    restored = _decode_ingress_item(json.loads(row[0]))
    assert restored.market_event == event.closed_kline
    assert restored.market_data_generation == generation
    assert restored.event.payload["source_payload"] == raw
