import json
from datetime import datetime, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime import binance_public as public
from gridlab.runtime.market_data import MarketDataGeneration
from gridlab.runtime.paired_capture import capture_records, verify_capture


def _records(symbol="BTCUSDT"):
    now = DomainTime(datetime.fromtimestamp(1796166001, timezone.utc))
    origin = public.BinancePublicMarketDataEnvironment.TESTNET
    config = public.BinancePublicMarketDataConfig(symbol=symbol, market_data_environment=origin)
    generation = MarketDataGeneration(
        "market-data-generation/v1", config.generation_source_name,
        config.websocket_endpoint, (f"{symbol.lower()}@trade",),
        "generation-1", None, "new", None, now, None,
    )
    yield public.BinanceGenerationStarted(generation)
    yield public.normalize_binance_public_message(
        json.dumps({"stream": f"{symbol.lower()}@trade", "data": {
            "e": "trade", "E": 1796166000456, "s": symbol, "t": 17,
            "p": "0.1000", "q": "3.00", "T": 1796166000456, "m": True,
        }}), config=config, received_time=now, generation_identity="generation-1",
    )


def test_capture_round_trip_identifies_missing_coverage(tmp_path):
    path = tmp_path / "testnet.jsonl"
    capture_records(path, public.BinancePublicMarketDataEnvironment.TESTNET, "BTCUSDT", _records())
    report = verify_capture(path)
    assert report["counts"]["market:TRADE"] == 1
    assert "missing rest_aggregate" in report["issues"]
    assert "capture ended without a complete terminal boundary" in report["issues"]
    assert not report["public_coverage_complete"]


def test_capture_rejects_cross_symbol_and_preserves_partial_file_on_budget_failure(tmp_path):
    origin = public.BinancePublicMarketDataEnvironment.TESTNET
    wrong = tmp_path / "wrong.jsonl"
    capture_records(wrong, origin, "BTCUSDT", _records("ETHUSDT"))
    with pytest.raises(ValueError, match="wrong symbol"):
        verify_capture(wrong)
    partial = tmp_path / "partial.jsonl"
    with pytest.raises(RuntimeError, match="byte budget"):
        capture_records(partial, origin, "BTCUSDT", _records(), max_bytes=200)
    assert "capture ended without a complete terminal boundary" in verify_capture(partial)["issues"]


def test_testnet_rest_observation_has_testnet_provenance():
    generation = next(_records()).generation
    now = generation.started_at
    response = public.BinanceHttpResponse(200, {}, json.dumps([
        {"a": 17, "p": "0.1000", "q": "3.00", "f": 42, "l": 42,
         "T": 1796166000456, "m": True, "M": True},
    ]).encode())
    arguments = dict(
        symbol="BTCUSDT", requested_from_id=17, limit=1, request_started_at=now,
        response_received_at=now, request_duration_seconds=0, max_response_bytes=4096,
    )
    testnet_page = public.parse_binance_aggregate_trade_rest_page(
        response, **arguments, market_data_environment=public.BinancePublicMarketDataEnvironment.TESTNET,
    )
    production_page = public.parse_binance_aggregate_trade_rest_page(response, **arguments)
    assert testnet_page.endpoint == public.BINANCE_TESTNET_AGGREGATE_TRADES_REST_ENDPOINT
    assert testnet_page.request_identity != production_page.request_identity
    with pytest.raises(ValueError, match="endpoint conflicts"):
        public.BinanceAggregateTradeObservationRecord(
            generation, "sha256:policy", production_page.observations[0],
        )
