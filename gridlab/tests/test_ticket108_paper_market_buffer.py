import threading
from datetime import datetime, timezone

import pytest

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BinancePublicMarketDataConfig,
    normalize_binance_public_message,
)
from gridlab.runtime.paper_market_buffer import buffer_paper_market_records


def test_paper_connector_keeps_reading_while_market_consumer_is_busy():
    advanced = threading.Event()
    closed = threading.Event()

    def source():
        try:
            yield "first trade"
            yield "depth update"
            advanced.set()
        finally:
            closed.set()

    records = buffer_paper_market_records(
        source(), stop_event=threading.Event(), max_records=8, max_bytes=8192,
    )
    with records as iterator:
        assert next(iterator) == "first trade"
        assert advanced.wait(1), "connector waited for the consumer to request depth"
        assert list(iterator) == ["depth update"]
    assert closed.is_set()


def test_paper_market_buffer_overflow_fails_closed_and_closes_source():
    closed = threading.Event()

    def source():
        try:
            yield "first"
            yield "second"
        finally:
            closed.set()

    records = buffer_paper_market_records(
        source(), stop_event=threading.Event(), max_records=1, max_bytes=8192,
    )
    with records as iterator:
        assert closed.wait(1)
        with pytest.raises(RuntimeError, match="Paper market-data buffer exceeded"):
            next(iterator)


def test_paper_wire_events_count_toward_source_budget_but_do_not_fill_handoff():
    raw = normalize_binance_public_message(
        '{"stream":"btceur@bookTicker",'
        '"data":{"u":1,"s":"BTCEUR","b":"99","B":"1","a":"101","A":"1"}}',
        config=BinancePublicMarketDataConfig(symbol="BTCEUR"),
        received_time=DomainTime(datetime(2026, 12, 22, tzinfo=timezone.utc)),
        generation_identity="test-generation",
    )
    assert raw is not None
    with buffer_paper_market_records(
        iter([raw] * 8 + ["derived depth"]), stop_event=threading.Event(),
        max_records=1, max_bytes=8192, max_source_records=9,
    ) as records:
        assert list(records) == ["derived depth"]
    with buffer_paper_market_records(
        iter([raw] * 9), stop_event=threading.Event(),
        max_records=1, max_bytes=8192, max_source_records=8,
    ) as records, pytest.raises(RuntimeError, match="source exceeded its record budget"):
        list(records)
