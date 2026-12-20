from concurrent.futures import Future
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime import testnet_application as app, testnet_bbo as bbo
from gridlab.runtime.binance_public import (
    BinanceCaptureMetrics,
    BinanceDepthSnapshotRecord,
    BinanceHttpResponse,
    BinanceConnectorIncident,
    BinanceGenerationClosed,
    BinanceGenerationStarted,
    normalize_binance_public_message,
    parse_binance_depth_snapshot,
)
from gridlab.runtime.market_data import CaptureQuality, DepthDecision, MarketDataGeneration, MarketIncident
from gridlab.runtime.testnet_private_api import TestnetApiError as ApiError, TestnetRestEvidence as RestEvidence
from gridlab.runtime.testnet_transport import TestnetHttpResponse as HttpResponse, TestnetTransportError as TransportError


class RecordedQuotes:
    config = app.TestnetApplicationConfig(symbol="ETHUSDT", base_asset="ETH")
    epoch = datetime(2026, 12, 10, tzinfo=timezone.utc)

    def __init__(self):
        self.tick = 0.0
        self.work = None
        self.next_body = self.book()
        self.error = None
        self.calls = 0
        self.outcomes = []
        self.generation = MarketDataGeneration(
            "market-data-generation/v1", "binance-testnet-public", "recorded",
            self.config.market_data_config().stream_names, "recorded-1", None, "new",
            None, self.now(), None,
        )
        self.selector = bbo.TestnetBBORefresh(
            fetch=self.fetch, required_symbols=self.config.required_bbo_symbols,
            wall_clock=self.now, monotonic=lambda: self.tick, submit=self.submit,
            observe=lambda event: self.outcomes.append(event["outcome"]),
        )
        self.selector.observe_market(BinanceGenerationStarted(self.generation))

    def now(self):
        return DomainTime(self.epoch + timedelta(seconds=self.tick))

    def book(self, *, update_id=101, bid="100", ask="101"):
        return {"lastUpdateId": update_id, "bids": [[bid, "2"]], "asks": [[ask, "3"]]}

    def fetch(self, *, symbol, read_deadline):
        assert symbol == "ETHUSDT"
        assert self.tick < read_deadline()
        self.calls += 1
        self.tick += 0.25
        if self.error is not None:
            raise self.error
        return RestEvidence(
            "GET", "/api/v3/depth", self.next_body, json.dumps(self.next_body), self.now(), 200,
        )

    def submit(self, work):
        assert self.work is None
        future = Future()
        self.work = (work, future)
        return future

    def finish_read(self):
        work, future = self.work
        self.work = None
        try:
            future.set_result(work())
        except Exception as error:
            future.set_exception(error)

    def depth(self, update_id):
        return self._normalize("ethusdt@depth@100ms", {
            "e": "depthUpdate", "s": "ETHUSDT", "E": int(self.now().value.timestamp() * 1000),
            "U": update_id, "u": update_id, "b": [["98", "1"]], "a": [],
        })

    def ticker(self, update_id=101, bid="100", ask="101"):
        return self._normalize("ethusdt@bookTicker", {
            "s": "ETHUSDT", "u": update_id, "b": bid, "B": "2", "a": ask, "A": "3",
        })

    def _normalize(self, stream, data):
        return normalize_binance_public_message(
            json.dumps({"stream": stream, "data": data}),
            config=self.config.market_data_config(), received_time=self.now(),
            generation_identity=self.generation.source_identity,
        )

    def bridge(self):
        assert self.selector.observe_market(self.depth(100))
        assert self.selector.observe_market(self.ticker())


@pytest.mark.parametrize("response_id", [99, 101])
def test_rest_fallback_uses_accepted_snapshot_floor_in_quiet_stream(response_id):
    market = RecordedQuotes()
    market.selector.poll()
    assert market.work is None
    snapshot = parse_binance_depth_snapshot(
        BinanceHttpResponse(200, {}, json.dumps(market.book(update_id=100)).encode()),
        symbol="ETHUSDT", limit=5, received_time=market.now(), max_response_bytes=4096,
    )
    market.selector.observe_market(BinanceDepthSnapshotRecord(
        market.generation.source_identity, snapshot, DepthDecision.ACCEPT,
    ))
    market.next_body = market.book(update_id=response_id)
    market.selector.poll()
    market.finish_read()
    result = market.selector.poll()
    assert market.calls == 1
    assert (result is not None) == (response_id >= snapshot.last_update_id)


def test_quiet_market_leaves_time_for_recovery_before_quote_expiry():
    from types import SimpleNamespace

    from gridlab.runtime.testnet_campaign_venue import TestnetCampaignGridIO

    market = RecordedQuotes()
    market.bridge()
    market.tick = 1.19
    market.selector.poll()
    assert market.work is None
    market.tick = 1.2
    market.selector.poll()
    assert market.work is not None
    market.finish_read()
    quote = market.selector.poll()
    grid = SimpleNamespace(last_quote_event=quote, profile=SimpleNamespace(symbol=quote.symbol))
    assert TestnetCampaignGridIO._validated_bbo(grid, market.now()) is not None
    market.tick = 6.6
    assert TestnetCampaignGridIO._validated_bbo(grid, market.now()) is None


def test_rest_confirms_unchanged_book_through_seventeen_seconds_of_ticker_silence():
    market = RecordedQuotes()
    market.bridge()
    assert market.selector.poll() is None
    assert market.work is None
    identities = set()
    for market.tick in (3.0, 6.0, 9.0, 12.0, 15.0):
        assert market.selector.poll() is None
        market.finish_read()
        observation = market.selector.poll()
        assert observation.best_bid_offer.bid_price == "100"
        assert observation.source_sequence == 101
        assert observation.exchange_event_time_ms is None
        assert observation.best_bid_offer.event_time != observation.received_time
        assert observation.stream_name == bbo.TESTNET_REST_DEPTH_BBO_STREAM
        identities.add(observation.source_event_key)
    market.tick = 17.0
    assert len(identities) == market.calls == 5
    assert app._testnet_quote_age(observation, market.now()) == timedelta(seconds=2)
    market.tick = 20.125
    assert app._testnet_quote_age(observation, market.now()) > timedelta(seconds=5)


def test_rest_accepts_newer_changed_snapshot_and_ignores_older_ticker():
    market = RecordedQuotes()
    market.bridge()
    market.next_body = market.book(update_id=103, bid="99")
    market.tick = 3
    market.selector.poll()
    market.finish_read()
    snapshot = market.selector.poll()
    assert snapshot.best_bid_offer.bid_price == "99"
    assert not market.selector.observe_market(market.ticker(102))
    with pytest.raises(ValueError, match="same order-book update"):
        market.selector.observe_market(market.ticker(103))
    market.tick = 17
    assert market.selector.poll() is None and market.work is None


@pytest.mark.parametrize("intervening", ["ticker", "disconnected", "new_generation", "depth_gap", "depth_ahead"])
def test_pending_rest_cannot_overwrite_newer_or_invalid_market(intervening):
    market = RecordedQuotes()
    market.bridge()
    market.tick = 3
    market.selector.poll()
    if intervening == "ticker":
        assert market.selector.observe_market(market.ticker(102, bid="99"))
    elif intervening == "disconnected":
        market.selector.observe_market(BinanceGenerationClosed(
            replace(market.generation, ended_at=market.now(), closure_reason="WEBSOCKET_DISCONNECTED"),
            DepthDecision.FAIL,
            CaptureQuality.FAILED,
            BinanceCaptureMetrics(0, 0, 0, 0, 0, 0, 0, 0),
        ))
    elif intervening == "new_generation":
        market.selector.observe_market(BinanceGenerationStarted(replace(
            market.generation, source_identity="recorded-2",
        )))
    elif intervening == "depth_gap":
        market.selector.observe_market(BinanceConnectorIncident(
            market.generation.source_identity, MarketIncident("DEPTH_SEQUENCE_GAP", "recorded gap"), True,
        ))
    else:
        market.selector.observe_market(market.depth(102))
    market.finish_read()
    assert market.selector.poll() is None
    assert market.outcomes == ["superseded_or_expired"]


@pytest.mark.parametrize("throttled", [False, True])
def test_rest_timeout_or_rate_limit_cannot_extend_quote_freshness(throttled):
    market = RecordedQuotes()
    market.bridge()
    market.error = (
        ApiError(HttpResponse(429, {"Retry-After": "30"}, {}, "{}"))
        if throttled else TransportError("test timeout")
    )
    market.tick = 3
    market.selector.poll()
    market.finish_read()
    assert market.selector.poll() is None
    market.tick = 6
    assert market.selector.poll() is None
    assert (market.work is None) is throttled


@pytest.mark.parametrize("retry_update", [101, 102])
def test_snapshot_behind_depth_gets_only_one_earlier_retry(retry_update):
    market = RecordedQuotes()
    market.bridge()
    market.tick = 3
    market.selector.poll()
    market.selector.observe_market(market.depth(102))
    market.finish_read()
    assert market.selector.poll() is None
    assert market.work is None
    market.tick = 4
    market.selector.poll()
    assert market.work is not None
    market.next_body = market.book(update_id=retry_update)
    market.finish_read()
    result = market.selector.poll()
    if retry_update == 102:
        assert result.source_sequence == 102
        assert app._testnet_quote_age(result, market.now()) == timedelta(seconds=0.25)
    else:
        assert result is None
        market.tick = 5
        market.selector.poll()
        assert market.work is None
        # A superseded response is not a transport outage. Resume normal
        # refresh cadence after the single accelerated retry.
        market.tick = 5.5
        market.selector.poll()
        assert market.work is not None
        market.next_body = market.book(update_id=103)
        market.finish_read()
        assert market.selector.poll().source_sequence == 103


def test_rest_selection_rejects_late_receipt_even_if_book_is_unchanged():
    market = RecordedQuotes()
    market.bridge()
    market.tick = 3
    market.selector.poll()
    market.finish_read()
    market.tick = 5.5
    assert market.selector.poll() is None
    assert market.outcomes == ["superseded_or_expired"]
