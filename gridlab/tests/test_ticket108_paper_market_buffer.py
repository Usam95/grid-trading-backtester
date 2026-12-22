import threading

import pytest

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
