from datetime import datetime, timedelta, timezone
import json
from threading import Event
from types import SimpleNamespace
import urllib.error
import urllib.request

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime import testnet_observation as observer
from gridlab.runtime.binance_public import (
    BinanceHttpResponse, BinancePublicMarketDataConfig, BinancePublicMarketDataEnvironment,
    BinancePublicTransportError, UrllibBinancePublicKlineRestTransport,
    normalize_binance_public_message, parse_binance_public_klines_rest_page,
)
from gridlab.runtime.testnet import BinanceTestnetCredential
from gridlab.runtime.testnet_private_api import TestnetRestEvidence as RestEvidence
from gridlab.runtime.testnet_symbol_decisions import TestnetSymbolFeedScheduler
from gridlab.runtime.testnet_transport import _SubscriptionOnlyTestnetWebSocket
from gridlab.runtime.testnet_user_stream import TestnetStreamIdle as StreamIdle
from test_ticket164_testnet_application import _kline
from test_ticket167_testnet_symbol_decisions import _normalized_public_event, _rules


def _rest_window(symbol, generation, at, *, changed=False):
    elapsed_ms = int(at.value.timestamp() * 1000)
    last_open = (elapsed_ms // 60_000 - 1) * 60_000
    prices = ("2000.00", "2001.00", "1999.00", "2000.00")
    rows = []
    for offset in range(5, -1, -1):
        row = _kline(last_open - offset * 60_000)
        row[1:5] = prices
        if changed and offset == 0:
            row[4] = "2000.50"
        rows.append(row)
    return parse_binance_public_klines_rest_page(
        BinanceHttpResponse(200, {}, json.dumps(rows).encode()),
        config=BinancePublicMarketDataConfig(
            symbol=symbol, kline_1m_enabled=True,
            market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
        ),
        received_time=at, venue_server_time_ms=elapsed_ms, generation_identity=generation,
    )


def _stream_copy(event, *, received_at, generation="generation"):
    bar = event.closed_kline
    payload = {
        "stream": f"{event.symbol.lower()}@kline_1m",
        "data": {
            "e": "kline", "E": int(received_at.value.timestamp() * 1000), "s": event.symbol,
            "k": {
                "t": bar.open_time_ms, "T": bar.close_time_ms, "s": event.symbol, "i": "1m",
                "f": 1, "L": 2, "o": bar.open, "c": bar.close, "h": bar.high,
                "l": bar.low, "v": bar.volume, "n": 2, "x": True,
                "q": "1", "V": "1", "Q": "1", "B": "0",
            },
        },
    }
    return normalize_binance_public_message(
        json.dumps(payload, separators=(",", ":")),
        config=BinancePublicMarketDataConfig(
            symbol=event.symbol, kline_1m_enabled=True,
            market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
        ),
        received_time=received_at,
        generation_identity=generation,
    )


def test_observation_egress_rejects_mutations_without_opening_a_connection():
    transport = observer.ObservationRestTransport()
    for method, path in (
        ("POST", "/api/v3/order"), ("POST", "/api/v3/order/test"), ("DELETE", "/api/v3/order"),
        ("POST", "/api/v3/order/cancelReplace"), ("POST", "/sapi/v1/asset/transfer"),
        ("GET", "https://api.binance.com/api/v3/account"),
    ):
        with pytest.raises(PermissionError):
            transport.request(method, path)
    assert transport.denied.is_set()
    assert transport.counts() == {}

    sent = []
    connection = _SubscriptionOnlyTestnetWebSocket(SimpleNamespace(send=sent.append))
    for method in ("order.place", "order.cancel", "order.cancelReplace", "order.test"):
        with pytest.raises(PermissionError):
            connection.send(json.dumps({"method": method}))
    connection.send(json.dumps({"method": "userDataStream.subscribe.signature"}))
    assert len(sent) == 1


def test_canonical_evaluator_keeps_hypothetical_outputs_non_executable():
    at = DomainTime(datetime(2026, 12, 11, 12, 0, 3, tzinfo=timezone.utc))
    profile = observer._configured_profiles()[0]
    grid = observer.GridObservation(
        profile, _rules(profile.symbol, at), None, None, generation="testnet-fixture",
        bars=_rest_window(profile.symbol, "testnet-fixture", at),
    )
    result = observer._hypothetical_decision(grid, at, "testnet-observation-fixture")
    assert result["strategy_configuration_id"].startswith("sha256:")
    assert result["executable_intents"] == 0
    assert result["result"] in {"evaluated", "refused"}


def test_one_disputed_candle_leaves_the_other_grid_scheduled(tmp_path):
    at = DomainTime(datetime(2026, 12, 11, 12, 0, 3, tzinfo=timezone.utc))
    scheduler = TestnetSymbolFeedScheduler()
    first, second = observer._configured_profiles()[:2]
    for profile in (first, second):
        scheduler.register_grid(grid_id=profile.grid_id, symbol=profile.symbol, generation_identity="generation")
    affected = observer.GridObservation(
        first, _rules(first.symbol, at), None, None, generation="generation",
        bars=_rest_window(first.symbol, "generation", at),
        pending=observer.Future(),
    )
    affected.pending.set_result(("generation", _rest_window(first.symbol, "generation", at, changed=True)))
    affected.next_kline = 100
    affected.refresh_window(1.0, None, None, scheduler, tmp_path / "events.jsonl")
    unaffected = observer.GridObservation(second, _rules(second.symbol, at), None, None, generation="generation")
    unaffected._admit_window(_rest_window(second.symbol, "generation", at), scheduler)
    assert affected.state(at) == ("refused", "conflicting_closed_candle")
    scheduled = scheduler.next_candle(now=at)
    assert scheduled.market_input.symbol == second.symbol
    assert scheduled.new_exposure_allowed
    evidence = json.loads((tmp_path / "events.jsonl").read_text())
    assert evidence["prior_public_row"]["row"]["close"] == "2000.00"
    assert evidence["replacement_public_row"]["row"]["close"] == "2000.50"


def test_kline_conflict_survives_stream_buffer_eviction_until_exact_rest_overlap(tmp_path):
    at = DomainTime(datetime(2026, 12, 11, 12, 0, 3, tzinfo=timezone.utc))
    first, second = observer._configured_profiles()[:2]
    scheduler = TestnetSymbolFeedScheduler()
    for profile in (first, second):
        scheduler.register_grid(grid_id=profile.grid_id, symbol=profile.symbol, generation_identity="generation")

    previous_rest = _rest_window(first.symbol, "generation", DomainTime(at.value - timedelta(minutes=1)))
    accepted_rest = _rest_window(first.symbol, "generation", at)
    stream_row = _stream_copy(accepted_rest[-1], received_at=at)
    affected = observer.GridObservation(
        first, _rules(first.symbol, at), None, None, generation="generation", bars=previous_rest,
        observed_stream_rows={stream_row.source_sequence: stream_row}, pending=observer.Future(), next_kline=100,
    )
    events_path = tmp_path / "events.jsonl"
    affected.pending.set_result(("generation", _rest_window(first.symbol, "generation", at, changed=True)))
    affected.refresh_window(1.0, None, None, scheduler, events_path)
    assert affected.unresolved_conflict is stream_row
    assert affected.problem == "conflicting_closed_candle"
    assert affected.conflict_count == 1

    peer = observer.GridObservation(second, _rules(second.symbol, at), None, None, generation="generation")
    peer._admit_window(_rest_window(second.symbol, "generation", at), scheduler)
    assert scheduler.next_candle(now=at).market_input.symbol == second.symbol

    # Simulate the rolling four-row buffer moving on before REST converges.
    affected.observed_stream_rows.clear()
    no_overlap = _rest_window(first.symbol, "generation", DomainTime(at.value + timedelta(minutes=10)))
    affected.pending = observer.Future()
    affected.pending.set_result(("generation", no_overlap))
    affected.refresh_window(2.0, None, None, scheduler, events_path)
    assert affected.unresolved_conflict is stream_row
    assert affected.problem == "conflicting_closed_candle"
    assert affected.bars == previous_rest

    # A later REST page that contains the retained candle with identical terms
    # is the only recovery; the older, conflicting page cannot be forgotten.
    recovery_at = DomainTime(at.value + timedelta(minutes=1))
    affected.pending = observer.Future()
    affected.pending.set_result(("generation", _rest_window(first.symbol, "generation", recovery_at)))
    affected.refresh_window(3.0, None, None, scheduler, events_path)
    assert affected.unresolved_conflict is None
    assert affected.problem is None
    assert affected.conflict_count == 1
    assert affected.state(recovery_at) == ("unknown", "market_warmup")

    evidence = [json.loads(line) for line in events_path.read_text().splitlines()]
    assert [row["type"] for row in evidence] == [
        "candle_conflict", "candle_conflict_retry", "candle_conflict_resolved",
    ]
    assert evidence[1]["outcome"] == "exact_overlap_unavailable"
    assert evidence[2]["resolution"] == "exact_candle_overlap"


def test_public_kline_network_error_refuses_one_grid_and_allows_exact_recovery(tmp_path, monkeypatch):
    at = DomainTime(datetime(2026, 12, 11, 12, 0, 3, tzinfo=timezone.utc))
    first, second = observer._configured_profiles()[:2]
    scheduler = TestnetSymbolFeedScheduler()
    for profile in (first, second):
        scheduler.register_grid(grid_id=profile.grid_id, symbol=profile.symbol, generation_identity="generation")
    affected = observer.GridObservation(
        first, _rules(first.symbol, at), None, None, generation="generation",
        bars=_rest_window(first.symbol, "generation", at), pending=observer.Future(), next_kline=101,
    )

    def unavailable(*args, **kwargs):
        raise urllib.error.URLError("recorded socket failure")

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: SimpleNamespace(open=unavailable))
    transport = UrllibBinancePublicKlineRestTransport(
        market_data_environment=BinancePublicMarketDataEnvironment.TESTNET,
    )
    with pytest.raises(BinancePublicTransportError) as failure:
        transport.get_klines(symbol=first.symbol, interval="1m", limit=10,
                             timeout_seconds=1, max_response_bytes=8192)
    affected.pending.set_exception(failure.value)
    evidence_path = tmp_path / "events.jsonl"
    affected.refresh_window(100, None, None, scheduler, evidence_path)
    assert affected.pending is None
    assert affected.state(at)[0] == "refused"
    assert json.loads(evidence_path.read_text())["symbol"] == first.symbol

    peer = observer.GridObservation(second, _rules(second.symbol, at), None, None, generation="generation")
    peer._admit_window(_rest_window(second.symbol, "generation", at), scheduler)
    assert scheduler.next_candle(now=at).market_input.symbol == second.symbol

    affected.pending = observer.Future()
    affected.pending.set_result(("generation", _rest_window(first.symbol, "generation", at)))
    affected.refresh_window(100.5, None, None, scheduler, evidence_path)
    assert affected.problem is None


def test_public_kline_route_violation_remains_terminal(tmp_path):
    at = DomainTime(datetime(2026, 12, 11, 12, 0, 3, tzinfo=timezone.utc))
    profile = observer._configured_profiles()[0]
    affected = observer.GridObservation(
        profile, _rules(profile.symbol, at), None, None, generation="generation",
        pending=observer.Future(),
    )
    affected.pending.set_exception(BinancePublicTransportError("public Kline endpoint refused HTTP redirect"))
    with pytest.raises(BinancePublicTransportError, match="refused HTTP redirect"):
        affected.refresh_window(0, None, None, TestnetSymbolFeedScheduler(), tmp_path / "events.jsonl")


def test_two_grid_observer_real_cadence_with_recorded_transport(tmp_path, monkeypatch):
    confirmed_account = {
        "accountType": "SPOT", "updateTime": 1,
        "balances": [{"asset": "USDT", "free": "10.000", "locked": "0.000"}],
    }

    class Reads:
        def account(self):
            return RestEvidence("GET", "/api/v3/account", confirmed_account,
                                       json.dumps(confirmed_account), observer._utc_now(), 200)

        def open_orders(self):
            return RestEvidence("GET", "/api/v3/openOrders", [], "[]", observer._utc_now(), 200)

        def server_time(self):
            now = observer._utc_now()
            return SimpleNamespace(body={"serverTime": int(now.value.timestamp() * 1000)})

    class Discipline:
        validation_retry_due = False
        placement_ready = True

        def report(self):
            return {"healthy": True}

    class Bootstrap:
        def __init__(self, *, config, receipt_clock):
            self.symbol = config.symbol

        def fetch_initial_window(self, *, generation_identity, received_at, venue_server_time_ms):
            return _rest_window(self.symbol, generation_identity, received_at)

    class Pump:
        def __init__(self, config, **kwargs):
            self.symbol = config.symbol
            self.first = True
            self.quote_at = 0.0
            self.generation = SimpleNamespace(source_identity=f"recorded-{config.symbol}")

        def poll(self, *, timeout_seconds):
            if self.first:
                self.first = False
                return observer.BinanceGenerationStarted(self.generation)
            now = observer.time.monotonic()
            if now - self.quote_at < 0.2:
                return None
            self.quote_at = now
            return _normalized_public_event(self.symbol, "bookTicker", self.generation.source_identity,
                                            observer._utc_now())

        def close(self):
            pass

    class PrivateConnection:
        def receive(self):
            Event().wait(0.06)
            raise StreamIdle("recorded empty user stream")

        def close(self):
            pass

    monkeypatch.setattr(observer, "_create_testnet_rest_api", lambda *a, **k: (Reads(), Discipline(), observer._utc_now))
    monkeypatch.setattr(observer, "_read_testnet_clock_evidence", lambda *args: None)
    monkeypatch.setattr(observer, "_TestnetMarketRecordPump", Pump)
    monkeypatch.setattr(observer, "TestnetKlineBootstrap", Bootstrap)
    monkeypatch.setattr(observer, "BinanceSpotTestnetUserDataStreamClient",
                        lambda *a, **k: SimpleNamespace(connect=PrivateConnection))
    monkeypatch.setattr(observer, "WARMUP_SECONDS", 6)
    at = observer._utc_now()
    settings = tuple((profile, _rules(profile.symbol, at)) for profile in observer._configured_profiles()[:2])
    result = observer._run_stage(
        tmp_path / "two", settings, BinanceTestnetCredential("recorded-key", "recorded-secret", "recorded-v1"),
        stop_file=tmp_path / "request-stop", revision="test", release_digest="test", duration=3,
    )
    assert result["status"] == "OBSERVED", result.get("blocker")
    assert observer._pair_passed(result), result
    assert result["persistence"]["observation_count"] >= 4
    assert result["grids"]["ETHUSDT"]["market_observations"] > 1
    assert result["grids"]["BTCUSDT"]["closed_candle_evaluations"] >= 1
