"""Bounded handoff between the Paper connector and the SQLite runner."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
import threading

from gridlab.runtime.binance_public import (
    BinanceAggregateTradeObservationRecord,
    BinanceConnectorIncident,
    BinanceDepthDerivedBBOObservationRecord,
    BinanceDepthSnapshotRecord,
    BinancePublicMarketEvent,
)


def _record_bytes(record: object) -> int:
    if isinstance(record, BinancePublicMarketEvent):
        payload = record.source_payload
    elif isinstance(record, BinanceDepthDerivedBBOObservationRecord):
        payload = record.source_event.source_payload
    elif isinstance(record, BinanceAggregateTradeObservationRecord):
        payload = record.observation.source_row_payload
    elif isinstance(record, BinanceDepthSnapshotRecord):
        payload = record.snapshot.source_payload
    elif isinstance(record, BinanceConnectorIncident):
        payload = record.incident.detail
    else:
        payload = ""
    # Charge both source bytes and a fixed allowance for per-record metadata.
    return len(payload.encode("utf-8")) + 512


@contextmanager
def buffer_paper_market_records(
    source: Iterator[object],
    *,
    stop_event: threading.Event,
    max_records: int,
    max_bytes: int,
    max_source_records: int = 500_000,
) -> Iterator[Iterator[object]]:
    """Keep reading the connector during SQLite work, preserving FIFO order."""
    if max_records <= 0 or max_bytes <= 0 or max_source_records <= 0:
        raise ValueError("Paper market-data buffer bounds must be positive")
    pending: deque[tuple[object, int]] = deque()
    condition = threading.Condition()
    pending_bytes = 0
    done = False
    failure: BaseException | None = None

    def publish_failure(exc: BaseException) -> None:
        nonlocal failure
        with condition:
            if failure is None:
                failure = exc
            condition.notify_all()

    def produce() -> None:
        nonlocal pending_bytes, done
        try:
            for record_number, record in enumerate(source, start=1):
                if stop_event.is_set():
                    break
                if record_number > max_source_records:
                    raise RuntimeError("Paper market-data source exceeded its record budget")
                if isinstance(record, BinanceConnectorIncident) and record.fatal:
                    raise RuntimeError(
                        f"Binance connector incident requires operator review: "
                        f"{record.incident.kind}: {record.incident.detail}"
                    )
                if isinstance(record, BinancePublicMarketEvent) and record.closed_kline is None:
                    # The connector has already consumed and validated this wire
                    # event. The Paper runner only admits its derived records.
                    continue
                size = _record_bytes(record)
                with condition:
                    if len(pending) >= max_records or pending_bytes + size > max_bytes:
                        raise RuntimeError(
                            "Paper market-data buffer exceeded its bounded capacity; "
                            f"records={len(pending)}/{max_records}; "
                            f"charged_bytes={pending_bytes}/{max_bytes}; next_record_bytes={size}"
                        )
                    pending.append((record, size))
                    pending_bytes += size
                    condition.notify()
        except BaseException as exc:
            publish_failure(exc)
        finally:
            try:
                close = getattr(source, "close", None)
                if callable(close):
                    close()
            except BaseException as exc:
                publish_failure(exc)
            finally:
                with condition:
                    done = True
                    condition.notify_all()

    def consume() -> Iterator[object]:
        nonlocal pending_bytes
        while True:
            with condition:
                condition.wait_for(lambda: pending or failure is not None or done)
                if failure is not None:
                    raise failure
                if not pending:
                    return
                record, size = pending.popleft()
                pending_bytes -= size
            yield record

    worker = threading.Thread(target=produce, name="paper-market-connector", daemon=True)
    worker.start()
    try:
        yield consume()
    finally:
        if worker.is_alive():
            stop_event.set()
            worker.join(timeout=15)
            if worker.is_alive():
                raise RuntimeError("Paper market-data connector did not stop within 15 seconds")
