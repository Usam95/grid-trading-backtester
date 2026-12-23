from dataclasses import replace
from datetime import datetime, timedelta, timezone

from gridlab.canonical.events import DomainTime
from gridlab.runtime import binance_public as public
from gridlab.runtime.market_data import DepthDerivedBBOObservation
from gridlab.runtime.paper_campaign_feed import FeedLimits, PaperCampaignFeed
from test_ticket108_aggregate_trade_provenance_ingress import _record
from test_ticket108_binance_public import (
    _aggregate_event,
    _aggregate_rest_page,
    _aggregate_rest_row,
    _depth,
)


NOW = DomainTime(datetime.fromtimestamp(1796166000.5, timezone.utc))


def records(feed):
    template = _record()
    gen = replace(
        template.generation,
        source_identity="generation-1",
        subscriptions=("btcusdt@aggTrade", "btcusdt@depth@100ms"),
    )
    event = _aggregate_event(101, received_time=NOW, generation_identity=gen.source_identity)
    page = _aggregate_rest_page(
        [_aggregate_rest_row(101)], requested_from_id=101, response_received_at=NOW
    )
    trade = public.BinanceAggregateTradeObservationRecord(
        gen, feed._policy.identity, page.observations[0]
    )
    diff = public.normalize_binance_public_message(
        _depth(100, 101),
        config=public.BinancePublicMarketDataConfig(symbol="BTCUSDT"),
        received_time=NOW,
        generation_identity=gen.source_identity,
    )
    depth_id = "sha256:" + "a" * 64
    obs = DepthDerivedBBOObservation(
        schema_version="market-depth-derived-bbo/v1",
        source_event_key=f"binance-depth-derived-bbo:BTCUSDT:{depth_id}:101",
        source_sequence_scope=f"depth-derived:{depth_id}",
        source_sequence=101,
        symbol="BTCUSDT",
        depth_generation_identity=depth_id,
        transport_generation_identity=gen.source_identity,
        snapshot_identity="sha256:" + "b" * 64,
        snapshot_last_update_id=99,
        snapshot_limit=2,
        first_update_id=100,
        final_update_id=101,
        event_time=DomainTime(datetime.fromtimestamp(1796166000.2, timezone.utc)),
        received_time=NOW,
        bid_price="0.1",
        bid_quantity="2",
        ask_price="0.2",
        ask_quantity="3",
        bid_coverage_bound="0.09",
        ask_coverage_bound="0.21",
        coverage_status="WITHIN_INITIAL_SNAPSHOT",
        derivation_rule_version="binance-depth-derived-bbo/v1",
        source_payload_identity=diff.source_payload_sha256,
    )
    depth = public.BinanceDepthDerivedBBOObservationRecord(gen, feed._policy.identity, diff, obs)
    return public.BinanceGenerationStarted(gen), event, trade, depth


def test_real_normalized_records_shared_with_recorder_and_fifo():
    now = [NOW]
    captured = []
    feed = PaperCampaignFeed(
        ("BTCUSDT", "ETHUSDT"),
        clock=lambda: now[0],
        recorder=lambda symbol, record: captured.append((symbol, record)),
    )
    inputs = records(feed)
    for record in inputs:
        assert feed.accept("BTCUSDT", record)
    assert not feed.status("BTCUSDT")["dispatch_ready"]
    assert [feed.pop("BTCUSDT") for _ in inputs] == list(inputs)
    assert [r for s, r in captured if s == "BTCUSDT"] == list(inputs)
    assert feed.status("BTCUSDT")["dispatch_ready"]
    assert feed.status("ETHUSDT")["queued_items"] == 0
    now[0] = DomainTime(NOW.value + timedelta(seconds=4))
    assert not feed.status("BTCUSDT")["dispatch_ready"]


def test_overflow_missing_overlap_and_cross_symbol_fail_closed():
    feed = PaperCampaignFeed(
        ("BTCUSDT",), clock=lambda: NOW, recorder=lambda *_: None, limits=FeedLimits(items=2)
    )
    start, event, trade, _ = records(feed)
    assert feed.accept("BTCUSDT", start)
    assert feed.accept("BTCUSDT", event)
    assert not feed.accept("BTCUSDT", trade)
    assert "capacity" in feed.status("BTCUSDT")["failure"]
    assert not feed.status("BTCUSDT")["dispatch_ready"]
    other = PaperCampaignFeed(("BTCUSDT",), clock=lambda: NOW, recorder=lambda *_: None)
    assert other.accept("BTCUSDT", start)
    assert not other.accept("BTCUSDT", trade)
    assert "overlap" in other.status("BTCUSDT")["failure"]
    cross = PaperCampaignFeed(("BTCUSDT", "ETHUSDT"), clock=lambda: NOW, recorder=lambda *_: None)
    assert cross.accept("ETHUSDT", start) is False
    assert cross.status("BTCUSDT")["failure"] is None


def test_rest_page_can_contain_nonconsecutive_aggregate_ids():
    feed = PaperCampaignFeed(("BTCUSDT",), clock=lambda: NOW, recorder=lambda *_: None)
    start, event, trade, _ = records(feed)
    page = _aggregate_rest_page(
        [_aggregate_rest_row(101), _aggregate_rest_row(105)],
        requested_from_id=101,
        response_received_at=NOW,
    )
    for record in (
        start,
        event,
        replace(trade, observation=page.observations[0]),
        replace(trade, observation=page.observations[1]),
    ):
        assert feed.accept("BTCUSDT", record)
    assert feed.status("BTCUSDT")["cursor"] == 105
