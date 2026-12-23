import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime import binance_public as public
from gridlab.runtime.hourly_capture import HourlyCapture
from gridlab.runtime.market_data import MarketDataGeneration
from gridlab.runtime.paired_replay_codec import encode_payload
from gridlab.runtime.strategy_capture_check import verify_strategy_inputs

NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)


def _rows():
    config = public.BinancePublicMarketDataConfig(
        symbol="BTCUSDT", market_data_environment=public.BinancePublicMarketDataEnvironment.TESTNET,
        raw_trade_stream_enabled=True, kline_1m_enabled=True,
    )
    generation = MarketDataGeneration(
        "market-data-generation/v1", config.generation_source_name, config.websocket_endpoint,
        ("btcusdt@trade",), "generation-1", None, "new", None, DomainTime(NOW), None,
    )
    event = public.normalize_binance_public_message(json.dumps({
        "stream": "btcusdt@trade", "data": {
            "e": "trade", "E": 1798027200000, "s": "BTCUSDT", "t": 17,
            "p": "0.1000", "q": "3.00", "T": 1798027200000, "m": True,
        },
    }), config=config, received_time=DomainTime(NOW), generation_identity="generation-1")
    rows = []
    for kind, record in (("source_open", public.BinanceGenerationStarted(generation)),
                         ("public_market", event)):
        rows.append({"schema": "testnet-strategy-input/v1", "position": len(rows) + 1,
                     "symbol": "BTCUSDT", "observed_at": DomainTime(NOW).identity_payload(),
                     "source": "pump", "kind": kind, "payload": encode_payload(kind, record)})
    return rows


def _write(path, rows):
    with HourlyCapture(path) as output:
        for row in rows:
            output.write(json.dumps(row).encode() + b"\n", at=NOW)


def test_missing_terminal_and_required_sources_are_incomplete(tmp_path):
    path = tmp_path / "inputs"
    _write(path, _rows())
    report = verify_strategy_inputs(path, ("BTCUSDT",))
    assert not report["complete"]
    assert report["symbols"]["BTCUSDT"]["counts"]["market:TRADE"] == 1
    assert "missing_terminal_boundary" in report["symbols"]["BTCUSDT"]["issues"]
    assert "missing_clock" in report["symbols"]["BTCUSDT"]["issues"]


@pytest.mark.parametrize("change", ["position", "symbol", "source", "digest"])
def test_invalid_strategy_records_fail_closed(tmp_path, change):
    rows = _rows()
    if change == "position":
        rows[1]["position"] = 4
    elif change == "symbol":
        rows[1]["symbol"] = "ETHUSDT"
    elif change == "source":
        rows[1]["source"] = "unknown"
    else:
        rows[1]["payload"]["digest"] = "sha256:bad"
    path = tmp_path / "inputs"
    _write(path, rows)
    with pytest.raises(ValueError):
        verify_strategy_inputs(path, ("BTCUSDT",))


def test_duplicate_public_response_fields_rejected(tmp_path):
    raw = '{"serverTime":1,"serverTime":2}'
    row = {"schema": "testnet-strategy-input/v1", "position": 1, "symbol": None,
           "observed_at": DomainTime(NOW).identity_payload(), "source": "public_rest",
           "kind": "clock", "payload": {"path": "/api/v3/time", "raw": raw,
           "sha256": hashlib.sha256(raw.encode()).hexdigest(),
           "sent_at": DomainTime(NOW).identity_payload()}}
    path = tmp_path / "inputs"
    _write(path, [row])
    with pytest.raises(ValueError, match="duplicate"):
        verify_strategy_inputs(path, ("BTCUSDT",))


def test_real_testnet_rest_quote_and_kline_window(tmp_path):
    from gridlab.runtime.testnet_bbo import testnet_rest_depth_quote

    config = public.BinancePublicMarketDataConfig(
        symbol="BTCUSDT", market_data_environment=public.BinancePublicMarketDataEnvironment.TESTNET,
        raw_trade_stream_enabled=True, kline_1m_enabled=True,
    )
    quote = testnet_rest_depth_quote(
        symbol="BTCUSDT", generation_identity="generation-1",
        request_started_at=DomainTime(NOW - timedelta(milliseconds=100)),
        response_received_at=DomainTime(NOW),
        source_payload='{"lastUpdateId":42,"bids":[["10.00","2.0"]],"asks":[["11.00","3.0"]]}',
    )
    opening = int((NOW - timedelta(minutes=2)).timestamp() * 1000)
    kline = [opening, "10.00", "12.00", "9.00", "11.00", "3.00", opening + 59999,
             "30.0", 3, "1.0", "10.0", "0"]
    candles = public.parse_binance_public_klines_rest_page(
        public.BinanceHttpResponse(200, {}, json.dumps([kline]).encode()),
        config=config, received_time=DomainTime(NOW),
        venue_server_time_ms=int(NOW.timestamp() * 1000), generation_identity="generation-1",
    )
    rows = _rows()[:1]
    for source, event in (("pump", quote), ("rest_window", candles[0])):
        rows.append({"schema": "testnet-strategy-input/v1", "position": len(rows) + 1,
                     "symbol": "BTCUSDT", "observed_at": DomainTime(NOW).identity_payload(),
                     "source": source, "kind": "public_market",
                     "payload": encode_payload("public_market", event)})
    path = tmp_path / "inputs"
    _write(path, rows)
    counts = verify_strategy_inputs(path, ("BTCUSDT",))["symbols"]["BTCUSDT"]["counts"]
    assert counts["market:BBO"] == 1
    assert counts["market:KLINE"] == 1


def test_disk_index_rejects_divergent_repeated_source_id(tmp_path):
    rows = _rows()
    raw = json.loads(rows[1]["payload"]["body"]["source_payload"])
    raw["data"]["p"] = "0.2000"
    config = public.BinancePublicMarketDataConfig(
        symbol="BTCUSDT", market_data_environment=public.BinancePublicMarketDataEnvironment.TESTNET,
        raw_trade_stream_enabled=True,
    )
    changed = public.normalize_binance_public_message(
        json.dumps(raw), config=config, received_time=DomainTime(NOW),
        generation_identity="generation-1",
    )
    rows.append({**rows[1], "position": 3, "payload": encode_payload("public_market", changed)})
    path = tmp_path / "inputs"
    _write(path, rows)
    with pytest.raises(ValueError, match="divergent"):
        verify_strategy_inputs(path, ("BTCUSDT",))
