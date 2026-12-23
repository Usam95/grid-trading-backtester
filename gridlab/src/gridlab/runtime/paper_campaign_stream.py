"""One production-public connector and bounded Ticket 108 buffer per Paper grid."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace

from gridlab.runtime.binance_public import (
    BinancePublicMarketDataConnector,
    BinancePublicMarketDataEnvironment,
    PersistentBinancePublicAggregateTradesRestTransport,
)
from gridlab.runtime.paper_launch import (
    MAX_BUFFERED_MARKET_BYTES,
    MAX_BUFFERED_MARKET_FRAMES,
    MAX_SOURCE_RECORDS,
    _market_data_config,
    _market_policy,
)
from gridlab.runtime.paper_market_buffer import buffer_paper_market_records
from gridlab.runtime.paper_campaign_plan import PaperGridPlan
from gridlab.runtime.paper_campaign_preflight import CAMPAIGN_SNAPSHOT_ATTEMPTS
from gridlab.runtime.paired_replay_codec import CapturedRestPage


@contextmanager
def campaign_stream(grid: PaperGridPlan, clock, stop_event, recorder):
    """Yield the connector and its FIFO iterator. Record every source item first.

    The recorder runs in the connector producer thread. Its failure propagates
    through the buffer and prevents delivery to the runtime.
    """
    if not grid.generation_identity or grid.symbol != grid.configuration.symbol:
        raise ValueError("Paper stream requires a bound grid generation")
    config = replace(
        _market_data_config(_market_policy()),
        symbol=grid.symbol,
        raw_trade_stream_enabled=True,
        max_snapshot_attempts=CAMPAIGN_SNAPSHOT_ATTEMPTS,
        market_data_environment=BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC,
    )
    transport = PersistentBinancePublicAggregateTradesRestTransport()
    try:
        connector = BinancePublicMarketDataConnector(
            config,
            aggregate_trade_rest_transport=transport,
            wall_clock=clock,
            generation_identity_factory=lambda: grid.generation_identity,
            bootstrap_observer=lambda record: recorder(grid.symbol, record),
            page_observer=lambda generation, page: recorder(
                grid.symbol, CapturedRestPage(generation, page)
            ),
        )

        def recorded():
            source = connector.records(stop_event=stop_event, max_reconnects=0)
            try:
                for position, record in enumerate(source, 1):
                    if position > MAX_SOURCE_RECORDS:
                        raise RuntimeError("Paper capture exceeded source record budget")
                    recorder(grid.symbol, record)
                    # Preserve the connector's terminal generation evidence even
                    # after STOP, without forwarding further economic inputs.
                    if not stop_event.is_set():
                        yield record
            finally:
                close = getattr(source, "close", None)
                if callable(close):
                    close()

        with buffer_paper_market_records(
            recorded(),
            stop_event=stop_event,
            max_records=MAX_BUFFERED_MARKET_FRAMES,
            max_bytes=MAX_BUFFERED_MARKET_BYTES,
            max_source_records=MAX_SOURCE_RECORDS,
        ) as records:
            yield connector, records
    finally:
        transport.close()
