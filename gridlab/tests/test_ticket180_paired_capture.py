import json
from datetime import datetime, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime import binance_public as public
from gridlab.runtime.campaign_capture import CampaignCapture
from gridlab.runtime.hourly_capture import verified_lines
from gridlab.runtime.paired_replay_codec import decode_payload
from gridlab.runtime.testnet_campaign_application import _stop_for_capture_failure
from gridlab.runtime.testnet_campaign_ingress import TestnetPrivateObservation as PrivateObservation
from types import SimpleNamespace
from test_ticket168_testnet_shared_admission import _manifest, _open_store
from gridlab.runtime.market_data import MarketDataGeneration
from gridlab.runtime.paired_capture import capture_records, verify_capture


def test_hourly_budget_is_independent_of_short_capture_limit(tmp_path, monkeypatch):
    from gridlab.runtime import paired_capture

    monkeypatch.setattr(paired_capture, "_MAX_BYTES", 200)
    origin = public.BinancePublicMarketDataEnvironment.TESTNET
    with pytest.raises(ValueError, match="byte budget"):
        capture_records(tmp_path / "short", origin, "BTCUSDT", _records(), max_bytes=10000)
    path = tmp_path / "hourly"
    capture_records(path, origin, "BTCUSDT", _records(), max_bytes=10000, hourly=True)
    assert verify_capture(path)["counts"]["market:TRADE"] == 1


def test_verification_index_rejects_excess_distinct_ids(monkeypatch):
    from gridlab.runtime import paired_capture

    monkeypatch.setattr(paired_capture, "MAX_VERIFICATION_IDS", 1)
    index = {}
    row = dict(a=1, p="1", q="1", f=1, l=1, T=1, m=True)
    paired_capture._observe_trade(index, row)
    paired_capture._observe_trade(index, row)
    with pytest.raises(ValueError, match="index exceeds"):
        paired_capture._observe_trade(index, {**row, "a": 2})


def test_disk_verification_preserves_conflicts_gaps_and_bounded_matches(monkeypatch):
    import sqlite3
    from gridlab.runtime import paired_capture as capture

    monkeypatch.setattr(capture, "MAX_REPORTED_MATCHES", 1)
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE facts(kind TEXT, id INTEGER, value TEXT NOT NULL, "
                   "PRIMARY KEY(kind,id)) WITHOUT ROWID")
        stream = capture._DiskIndex(db, "stream")
        rest = capture._DiskIndex(db, "rest")
        individual = capture._DiskIndex(db, "individual")
        for key in (1, 2, 4):
            stream.setdefault(key, ("fact", key))
            rest.setdefault(key, ("fact", key))
            individual.setdefault(key, "fingerprint")
        assert stream.setdefault(1, ("fact", 1)) == ("fact", 1)
        matches, count, missing, individual_gap, rest_gap = capture._disk_summary(db)
        assert (matches, count, missing, individual_gap, rest_gap) == ([1], 3, False, True, True)
        stream.setdefault(5, ("fact", 5))
        assert capture._disk_summary(db)[2]
        rest.setdefault(5, ("different", 5))
        with pytest.raises(ValueError, match="disagree"):
            capture._disk_summary(db)


@pytest.mark.parametrize("number", ["NaN", "Infinity", "1e999"])
def test_capture_rejects_nonfinite_json(tmp_path, number):
    path = tmp_path / "capture.jsonl"
    capture_records(path, public.BinancePublicMarketDataEnvironment.TESTNET, "BTCUSDT", _records())
    header, rest = path.read_bytes().split(b"\n", 1)
    path.write_bytes(header[:-1] + b',"extra":' + number.encode() + b"}\n" + rest)
    with pytest.raises(ValueError, match="non-finite"):
        verify_capture(path)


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


def test_normalized_trade_must_match_source_even_with_recomputed_digest(tmp_path):
    from gridlab.canonical._identity import content_identity

    path = tmp_path / "altered.jsonl"
    capture_records(path, public.BinancePublicMarketDataEnvironment.TESTNET, "BTCUSDT", _records())
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    payload = rows[2]["payload"]
    payload["body"]["trade"]["price"] = "99999"
    payload["digest"] = content_identity(payload["schema"], payload["body"])
    path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
    with pytest.raises(ValueError, match="normalized"):
        verify_capture(path)


def test_raw_trade_gap_is_explicit_even_with_sequential_capture_positions(tmp_path):
    generation, first = _records()
    config = public.BinancePublicMarketDataConfig(
        symbol="BTCUSDT", market_data_environment=public.BinancePublicMarketDataEnvironment.TESTNET,
    )
    raw = json.loads(first.source_payload)
    raw["data"]["t"] += 2
    second = public.normalize_binance_public_message(
        json.dumps(raw), config=config, received_time=first.received_time,
        generation_identity=first.generation_identity,
    )
    path = tmp_path / "gap.jsonl"
    capture_records(path, config.market_data_environment, "BTCUSDT", (generation, first, second))
    assert "individual trade ID gap" in verify_capture(path)["issues"]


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


def test_testnet_rest_observation_has_testnet_provenance(tmp_path):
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
    from gridlab.runtime.paired_replay_codec import CapturedRestPage

    path = tmp_path / "rest"
    record = public.BinanceAggregateTradeObservationRecord(
        generation, "sha256:policy", testnet_page.observations[0],
    )
    origin = public.BinancePublicMarketDataEnvironment.TESTNET
    page = CapturedRestPage(generation.source_identity, testnet_page)
    capture_records(path, origin, "BTCUSDT", [next(_records()), page, record], hourly=True)
    report = verify_capture(path)
    assert report["counts"]["rest_page"] == 1
    assert "missing rest_page" not in report["issues"]
    _, _, raw, *_ = verified_lines(path)
    assert json.loads(raw)["payload"]["body"]["source_payload"] == testnet_page.source_payload
    missing = tmp_path / "missing"
    capture_records(missing, origin, "BTCUSDT", [next(_records()), record])
    assert "missing rest_page" in verify_capture(missing)["issues"]
    with pytest.raises(ValueError, match="endpoint conflicts"):
        public.BinanceAggregateTradeObservationRecord(
            generation, "sha256:policy", production_page.observations[0],
        )


def test_manifest_generation_cannot_be_substituted(tmp_path):
    from test_ticket179_paired_experiment import manifest
    plan = manifest()
    path = tmp_path / "wrong-generation"
    origin = public.BinancePublicMarketDataEnvironment.TESTNET
    with pytest.raises(ValueError, match="generation"):
        capture_records(path, origin, "BTCUSDT", _records(), manifest=plan)


def test_campaign_fanout_keeps_symbols_and_worker_failure_separate(tmp_path):
    class RecordedConnector:
        def __init__(self, config, *, wall_clock, bootstrap_observer, page_observer):
            self.symbol = config.symbol

        def records(self, *, stop_event, max_reconnects):
            yield from _records(self.symbol)
            if self.symbol == "ETHUSDT":
                raise OSError("recorded storage fault")

    directory = tmp_path / "campaign-capture"
    with pytest.raises(RuntimeError, match="coverage is incomplete"), CampaignCapture(
        directory, public.BinancePublicMarketDataEnvironment.TESTNET,
        ("BTCUSDT", "ETHUSDT"), clock=None, connector_factory=RecordedConnector,
    ):
        pass
    status = json.loads((directory / "public-coverage.json").read_text())
    assert status["BTCUSDT"]["symbol"] == "BTCUSDT"
    assert status["BTCUSDT"]["counts"]["market:TRADE"] == 1
    assert status["ETHUSDT"] == {"public_coverage_complete": False, "error_type": "OSError"}
    assert verify_capture(directory / "ETHUSDT")["symbol"] == "ETHUSDT"


def test_private_recorder_failure_latches_account_stop_in_sqlite(tmp_path, monkeypatch):
    class QuietConnector:
        def __init__(self, config, *, wall_clock, bootstrap_observer, page_observer):
            self.symbol = config.symbol

        def records(self, *, stop_event, max_reconnects):
            yield from _records(self.symbol)
            stop_event.wait(5)

    directory = tmp_path / "capture"
    database = tmp_path / "campaign.sqlite3"
    _, admission = _open_store(database, _manifest())
    now = next(_records()).generation.started_at
    with pytest.raises(RuntimeError, match="coverage is incomplete"), CampaignCapture(
        directory, public.BinancePublicMarketDataEnvironment.TESTNET,
        ("BTCUSDT", "ETHUSDT"), clock=lambda: now, connector_factory=QuietConnector,
    ) as capture:
        application = SimpleNamespace(
            campaign_capture=capture, io=SimpleNamespace(clock=lambda: now),
            runner=SimpleNamespace(admission=admission),
        )
        observation = PrivateObservation(now, reconciliation_required="authenticated_balance_delta_requires_full_snapshot")
        capture.record_private(observation)
        assert not _stop_for_capture_failure(application)
        def fail_write(_line, *, at):
            raise OSError("recorded disk fault")

        monkeypatch.setattr(capture._private, "write", fail_write)
        capture.record_private(observation)
        assert _stop_for_capture_failure(application)

    import sqlite3

    with sqlite3.connect(database) as db:
        row = db.execute("SELECT scope, grid_id FROM testnet_campaign_stops").fetchone()
    assert row == ("account", None)
    record = json.loads(b"".join(verified_lines(
        directory / "private-observations", require_complete=False,
    )))
    assert decode_payload(record["kind"], record["payload"])["reconciliation_required"] == (
        "authenticated_balance_delta_requires_full_snapshot"
    )
