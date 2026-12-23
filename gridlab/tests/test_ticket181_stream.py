import threading
from types import SimpleNamespace

import pytest

from gridlab.runtime import paper_campaign_stream as stream
from gridlab.runtime import binance_public as public
from test_ticket181_feed import NOW, records
from gridlab.runtime.paper_campaign_feed import PaperCampaignFeed


def test_stream_uses_one_production_connector_and_records_before_buffer(monkeypatch):
    feed = PaperCampaignFeed(("BTCUSDT",), clock=lambda: NOW, recorder=lambda *_: None)
    start, wire, trade, depth = records(feed)
    seen, settings, closed = [], [], []

    class Transport:
        def close(self):
            closed.append(True)

    class Connector:
        def __init__(self, config, **kwargs):
            settings.append((config, kwargs))

        def records(self, *, stop_event, max_reconnects):
            assert max_reconnects == 0
            yield from (start, wire, trade, depth)

    monkeypatch.setattr(stream, "PersistentBinancePublicAggregateTradesRestTransport", Transport)
    monkeypatch.setattr(stream, "BinancePublicMarketDataConnector", Connector)
    grid = SimpleNamespace(
        symbol="BTCUSDT",
        generation_identity="generation-1",
        configuration=SimpleNamespace(symbol="BTCUSDT"),
    )
    with stream.campaign_stream(
        grid, lambda: NOW, threading.Event(), lambda s, r: seen.append((s, r))
    ) as (_, items):
        assert list(items) == [start, trade, depth]
    assert seen == [("BTCUSDT", item) for item in (start, wire, trade, depth)]
    config, kwargs = settings[0]
    assert config.symbol == "BTCUSDT"
    assert config.max_snapshot_attempts == 2
    assert (
        config.market_data_environment
        is public.BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC
    )
    assert config.aggregate_trade_reconciliation_policy == stream._market_policy()
    assert kwargs["generation_identity_factory"]() == "generation-1"
    assert closed == [True]


def test_stop_records_tail_without_delivering_it(monkeypatch):
    stop = threading.Event()
    seen = []

    class Connector:
        def __init__(self, *args, **kwargs):
            pass

        def records(self, **kwargs):
            stop.set()
            yield "pending"
            yield "terminal"

    monkeypatch.setattr(stream, "BinancePublicMarketDataConnector", Connector)
    grid = SimpleNamespace(symbol="ETHUSDT", generation_identity="eth",
                           configuration=SimpleNamespace(symbol="ETHUSDT"))
    with stream.campaign_stream(grid, lambda: NOW, stop, lambda s, r: seen.append(r)) as (_, items):
        assert list(items) == []
    assert seen == ["pending", "terminal"]


def test_recorder_failure_prevents_delivery_and_closes_transport(monkeypatch):
    closed = []

    class Transport:
        def close(self):
            closed.append(True)

    class Connector:
        def __init__(self, *args, **kwargs):
            pass

        def records(self, **kwargs):
            yield object()

    def fail(*_):
        raise OSError("capture unavailable")

    monkeypatch.setattr(stream, "PersistentBinancePublicAggregateTradesRestTransport", Transport)
    monkeypatch.setattr(stream, "BinancePublicMarketDataConnector", Connector)
    grid = SimpleNamespace(
        symbol="BTCUSDT",
        generation_identity="generation-1",
        configuration=SimpleNamespace(symbol="BTCUSDT"),
    )
    with stream.campaign_stream(grid, lambda: NOW, threading.Event(), fail) as (_, items):
        with pytest.raises(OSError, match="capture unavailable"):
            next(items)
    assert closed == [True]
