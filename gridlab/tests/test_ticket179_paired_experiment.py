import copy

import pytest

from gridlab.runtime.paired_experiment import GRID_FIELDS, manifest_identity, validate_replay_segment
from gridlab.runtime.paired_replay_codec import decode_payload, encode_payload
from gridlab.runtime.binance_public import BinancePublicMarketDataConfig, normalize_binance_public_message
from gridlab.canonical.events import DomainTime
from datetime import datetime, timezone
from gridlab.runtime.testnet import parse_execution_report


def test_testnet_execution_parser_output_is_redacted_and_exact():
    event = parse_execution_report({
        "e": "executionReport", "s": "BTCUSDT", "c": "grid-order", "i": "12",
        "t": 7, "x": "TRADE", "X": "PARTIALLY_FILLED", "l": "0.001",
        "z": "0.001", "n": "0.02", "N": "USDT", "E": 1700000000000,
        "signature": "must-not-be-exported",
    })
    encoded = encode_payload("testnet_execution", event)
    body = decode_payload("testnet_execution", encoded)
    assert body["trade_id"] == 7
    assert body["commission"]["value"] == "0.02"
    assert "must-not-be-exported" not in repr(encoded)


def manifest():
    runs = {}
    for mode, origin in [
        ("ENGINEERING_PAPER", "BINANCE_SPOT_PRODUCTION"),
        ("TESTNET", "BINANCE_SPOT_TESTNET"),
    ]:
        grid = dict.fromkeys(GRID_FIELDS, "0")
        grid.update(symbol="BTCUSDT", grid_id=mode, epoch_id=mode, market_generation_id=mode)
        runs[mode] = {
            "origin": origin, "run_id": mode, "account_generation_id": mode,
            "build_digest": "sha256:" + "0" * 64, "dependency_digest": "sha256:" + "1" * 64,
            "policy_versions": {"fill": "v1"}, "clock_source": "recorded",
            "clock_uncertainty_us": 100, "grids": [grid],
        }
    return {
        "schema_version": "paired-experiment/v1", "authority": "NON_QUALIFYING",
        "experiment_id": "pilot", "starts_at": "2026-12-22T00:00:00Z",
        "ends_at": "2026-12-22T01:00:00Z", "runs": runs, "symbol_pairs": [["BTCUSDT", "BTCUSDT"]],
    }


def test_manifest_identity_binds_inputs_and_is_independent_of_key_order():
    original = manifest()
    reordered = copy.deepcopy(original)
    reordered["runs"] = dict(reversed(list(reordered["runs"].items())))
    assert manifest_identity(original) == manifest_identity(reordered)
    reordered["runs"]["TESTNET"]["grids"][0]["fees"] = "0.001"
    assert manifest_identity(original) != manifest_identity(reordered)


def test_manifest_rejects_bad_schema_and_symbol():
    value = manifest()
    value["symbol_pairs"][0][1] = "ETHUSDT"
    with pytest.raises(ValueError, match="symbol mapping"):
        manifest_identity(value)
    value["schema_version"] = "paired-experiment/v2"
    with pytest.raises(ValueError, match="unsupported"):
        manifest_identity(value)


def test_segment_rejects_wrong_generation_missing_opening_and_reordered_inputs():
    grid = manifest()["runs"]["TESTNET"]["grids"][0]
    opening = dict(grid, journal_position=3, monotonic_offset_us=0)
    raw = ('{"stream":"btcusdt@trade","data":{"e":"trade","E":1796166000456,'
           '"s":"BTCUSDT","t":17,"p":"0.1000","q":"3.00","T":1796166000456,"m":true}}')
    event = normalize_binance_public_message(
        raw,
        config=BinancePublicMarketDataConfig(symbol="BTCUSDT", raw_trade_stream_enabled=True),
        received_time=DomainTime(datetime.fromtimestamp(1796166001, timezone.utc)),
        generation_identity="TESTNET",
    )
    payload = encode_payload("public_market", event)
    assert decode_payload("public_market", payload)["source_payload"] == raw
    with pytest.raises(ValueError, match="digest mismatch"):
        decode_payload("public_market", dict(payload, body={"symbol": "ETHUSDT"}))
    record = dict(grid, journal_position=4, monotonic_offset_us=1, kind="public_market",
                  schema_version="paired-replay-input/v1", payload=payload)
    validate_replay_segment(grid, opening, [record])
    with pytest.raises(ValueError, match="generation"):
        validate_replay_segment(grid, opening, [dict(record, market_generation_id="other")])
    with pytest.raises(ValueError, match="durable order"):
        validate_replay_segment(grid, opening, [dict(record, journal_position=5), record])
    with pytest.raises(ValueError, match="opening state"):
        validate_replay_segment(grid, {}, [record])
