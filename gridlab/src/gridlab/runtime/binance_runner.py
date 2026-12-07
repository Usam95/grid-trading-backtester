from __future__ import annotations

from dataclasses import dataclass
import math
import threading
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Protocol

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.binance_public import (
    BinanceAggregateTradeObservationRecord,
    BinanceConnectorIncident,
    BinanceDepthSnapshotRecord,
    BinanceDepthDerivedBBOObservationRecord,
    BinanceGenerationClosed,
    BinanceGenerationStarted,
    BinancePublicMarketDataConnector,
    BinancePublicMarketEvent,
)
from gridlab.runtime.binance_safety_source import (
    BinanceExchangeInfoEvidenceV1,
    BinanceSafetySourceCollector,
    BinanceServerTimeEvidenceV1,
)
from gridlab.runtime.isolated import (
    MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE,
    RuntimePhase,
    SQLiteModeIsolatedRuntime,
)
from gridlab.runtime.market_data import MarketDataGeneration
from gridlab.runtime.paper import PaperModeAdapter


class _Connector(Protocol):
    def records(
        self,
        *,
        stop_event: threading.Event,
        max_reconnects: int,
    ) -> Iterator[object]: ...


class _Ingress(Protocol):
    def bind_generation(self, record: BinanceGenerationStarted) -> None: ...

    def admit(
        self,
        record: BinanceAggregateTradeObservationRecord | BinanceDepthDerivedBBOObservationRecord,
        *,
        committed_at: DomainTime,
    ) -> object: ...

    def admit_closed_kline(
        self,
        record: BinancePublicMarketEvent,
        *,
        committed_at: DomainTime,
    ) -> object: ...


class _Runtime(Protocol):
    def projection(self): ...

    def process_next(self, *, committed_at: DomainTime): ...

    def recover(self, *, recovered_at: DomainTime): ...

    def dispatch_next(
        self, adapter: PaperModeAdapter, *, dispatched_at: DomainTime
    ) -> object | None: ...

    def admit_transport_observation(self, item: object, *, committed_at: DomainTime) -> object: ...

    def admit_binance_safety_source_evidence(
        self,
        evidence: BinanceServerTimeEvidenceV1 | BinanceExchangeInfoEvidenceV1,
        *,
        generation: MarketDataGeneration,
        committed_at: DomainTime,
    ) -> object: ...


@dataclass(frozen=True, slots=True)
class BinanceRunnerResult:
    records_seen: int
    observations_admitted: int
    ingress_items_processed: int
    stop_reason: str
    paper_dispatches: int = 0
    start_confirmed: bool = False
    generation: MarketDataGeneration | None = None


class BinancePublicRuntimeRunner:
    """Explicitly started, bounded, non-economic driver for public market data."""

    def __init__(
        self,
        *,
        connector: BinancePublicMarketDataConnector | _Connector,
        ingress: BinancePublicMarketDataRuntimeIngress | _Ingress,
        runtime: SQLiteModeIsolatedRuntime | _Runtime,
        clock: Callable[[], DomainTime],
        paper_adapter: PaperModeAdapter | None = None,
        safety_source_collector: BinanceSafetySourceCollector | None = None,
        safety_source_refresh_interval: timedelta | None = None,
    ) -> None:
        self._connector = connector
        self._ingress = ingress
        self._runtime = runtime
        self._clock = clock
        if paper_adapter is not None and not isinstance(paper_adapter, PaperModeAdapter):
            raise TypeError("Paper dispatch requires the existing PaperModeAdapter")
        self._paper_adapter = paper_adapter
        if (
            paper_adapter is not None
            and paper_adapter.execution_policy_identity is not None
            and safety_source_collector is None
        ):
            raise ValueError("ENGINEERING_PAPER requires explicit public safety-source collection")
        if safety_source_collector is None:
            if safety_source_refresh_interval is not None:
                raise ValueError("a safety source refresh interval requires a collector")
        elif (
            not isinstance(safety_source_collector, BinanceSafetySourceCollector)
            or not isinstance(safety_source_refresh_interval, timedelta)
            or safety_source_refresh_interval <= timedelta(0)
        ):
            raise ValueError(
                "enabled safety source collection requires a positive refresh interval"
            )
        self._safety_source_collector = safety_source_collector
        self._safety_source_refresh_interval = safety_source_refresh_interval

    def run(
        self,
        *,
        operator_start_confirmed: bool,
        stop_event: threading.Event,
        max_records: int,
        max_seconds: float,
        records: Iterator[object] | None = None,
        initial_generation: MarketDataGeneration | None = None,
        start_after_initial_baseline: Callable[[DomainTime], None] | None = None,
    ) -> BinanceRunnerResult:
        if operator_start_confirmed is not True:
            raise ValueError("explicit operator start confirmation is required")
        if not isinstance(stop_event, threading.Event):
            raise TypeError("an operator-controlled stop event is required")
        if type(max_records) is not int or max_records <= 0:
            raise ValueError("max_records must be a positive integer")
        if (
            isinstance(max_seconds, bool)
            or not isinstance(max_seconds, (int, float))
            or not math.isfinite(max_seconds)
            or max_seconds <= 0
        ):
            raise ValueError("max_seconds must be finite and positive")
        if (records is None) != (initial_generation is None):
            raise ValueError("a pre-opened record iterator requires its exact bound generation")
        if initial_generation is not None and not isinstance(
            initial_generation, MarketDataGeneration
        ):
            raise TypeError("pre-opened Paper session requires a typed market-data generation")
        if start_after_initial_baseline is not None and not callable(start_after_initial_baseline):
            raise TypeError("initial Paper START boundary must be callable")
        if start_after_initial_baseline is not None and self._paper_adapter is None:
            raise ValueError("baseline-gated Paper START requires the local Paper adapter")
        phase = self._runtime.projection().runtime_phase
        if phase is not RuntimePhase.OPERATING and not (
            phase is RuntimePhase.FROZEN_READY and start_after_initial_baseline is not None
        ):
            raise RuntimeError(
                "runtime is not OPERATING; explicit recovery and resume are required"
            )

        records_seen = 0
        observations_admitted = 0
        ingress_items_processed = 0
        paper_dispatches = 0
        stop_reason = "connector_exhausted"
        time_budget_expired = threading.Event()

        def stop_for_time_budget() -> None:
            time_budget_expired.set()
            stop_event.set()

        timer = threading.Timer(float(max_seconds), stop_for_time_budget)
        record_iterator = None
        generation_bound = False
        active_generation: MarketDataGeneration | None = None
        last_safety_refresh: DomainTime | None = None
        started_from_frozen = False
        start_confirmed = False
        pending_market_records: list[
            BinanceAggregateTradeObservationRecord | BinanceDepthDerivedBBOObservationRecord
        ] = []
        timer.start()

        def drain_paper_outbox() -> None:
            nonlocal ingress_items_processed, paper_dispatches
            adapter = self._paper_adapter
            if (
                adapter is None
                or not generation_bound
                or self._runtime.projection().runtime_phase is not RuntimePhase.OPERATING
            ):
                return
            while (
                not stop_event.is_set()
                and paper_dispatches < max_records
                and ingress_items_processed < max_records
            ):
                acknowledgement = self._runtime.dispatch_next(adapter, dispatched_at=self._clock())
                if acknowledgement is None:
                    return
                paper_dispatches += 1
                self._runtime.admit_transport_observation(
                    acknowledgement, committed_at=self._clock()
                )
                while not stop_event.is_set() and ingress_items_processed < max_records:
                    entry = self._runtime.process_next(committed_at=self._clock())
                    if entry is None:
                        break
                    ingress_items_processed += 1

        def maybe_start_after_baseline() -> None:
            nonlocal start_confirmed, started_from_frozen
            callback = start_after_initial_baseline
            if callback is None or start_confirmed:
                return
            projection = self._runtime.projection()
            if projection.runtime_phase is RuntimePhase.OPERATING:
                start_confirmed = True
                return
            if getattr(projection, "paper_initial_risk_baseline", None) is None:
                return
            callback(self._clock())
            if self._runtime.projection().runtime_phase is not RuntimePhase.OPERATING:
                raise RuntimeError(
                    "Paper START callback returned without a durably OPERATING runtime"
                )
            start_confirmed = True
            started_from_frozen = True

        def flush_market_observations() -> None:
            nonlocal observations_admitted, ingress_items_processed
            if not pending_market_records:
                return
            batch = tuple(pending_market_records)
            pending_market_records.clear()

            admit_batch = getattr(self._ingress, "admit_batch", None)
            if callable(admit_batch):
                receipts = tuple(admit_batch(batch, clock=self._clock))
            else:
                receipts = tuple(
                    self._ingress.admit(record, committed_at=self._clock()) for record in batch
                )
            observations_admitted += sum(
                bool(getattr(receipt, "admitted", True)) for receipt in receipts
            )
            refusal = next(
                (
                    receipt
                    for receipt in receipts
                    if not getattr(receipt, "admitted", True)
                    and not getattr(receipt, "duplicate", False)
                ),
                None,
            )

            remaining_items = max_records - ingress_items_processed
            batch_limit = min(len(batch), remaining_items)
            if batch_limit > 0:
                process_batch = getattr(self._runtime, "process_next_batch", None)
                if callable(process_batch):
                    entries = tuple(process_batch(max_items=batch_limit, clock=self._clock))
                else:
                    processed_entries = []
                    for _ in range(remaining_items):
                        entry = self._runtime.process_next(committed_at=self._clock())
                        if entry is None:
                            break
                        processed_entries.append(entry)
                    entries = tuple(processed_entries)
                ingress_items_processed += len(entries)
                for _entry in entries:
                    maybe_start_after_baseline()
            if refusal is not None:
                raise RuntimeError(
                    "Binance market-data ingress batch was refused by runtime backpressure"
                )
            drain_paper_outbox()

        def refresh_safety_source() -> None:
            nonlocal last_safety_refresh, ingress_items_processed
            collector = self._safety_source_collector
            if collector is None:
                return
            assert active_generation is not None
            symbol = _symbol_from_generation(active_generation)
            evidence = (
                collector.collect_server_time(),
                collector.collect_exchange_info(symbol=symbol),
            )
            for item in evidence:
                self._runtime.admit_binance_safety_source_evidence(
                    item, generation=active_generation, committed_at=self._clock()
                )
                while not stop_event.is_set():
                    entry = self._runtime.process_next(committed_at=self._clock())
                    if entry is None:
                        break
                    ingress_items_processed += 1
                    maybe_start_after_baseline()
            last_safety_refresh = self._clock()

        try:
            if initial_generation is not None:
                self._ingress.bind_generation(BinanceGenerationStarted(initial_generation))
                active_generation = initial_generation
                generation_bound = True
                record_iterator = iter(records)
                refresh_safety_source()
                maybe_start_after_baseline()
            else:
                record_iterator = iter(
                    self._connector.records(stop_event=stop_event, max_reconnects=0)
                )
            while not stop_event.is_set():
                try:
                    record = next(record_iterator)
                except StopIteration:
                    flush_market_observations()
                    break
                records_seen += 1
                if not isinstance(
                    record,
                    (
                        BinanceAggregateTradeObservationRecord,
                        BinanceDepthDerivedBBOObservationRecord,
                    ),
                ):
                    flush_market_observations()
                if (
                    generation_bound
                    and self._safety_source_collector is not None
                    and last_safety_refresh is not None
                    and not isinstance(record, BinanceGenerationStarted)
                    and self._clock().value - last_safety_refresh.value
                    >= self._safety_source_refresh_interval
                ):
                    refresh_safety_source()
                if isinstance(record, BinanceGenerationStarted):
                    if generation_bound:
                        raise RuntimeError(
                            "connector started a second generation; reconnect requires operator review"
                        )
                    self._ingress.bind_generation(record)
                    active_generation = record.generation
                    generation_bound = True
                    refresh_safety_source()
                    maybe_start_after_baseline()
                elif isinstance(
                    record,
                    (
                        BinanceAggregateTradeObservationRecord,
                        BinanceDepthDerivedBBOObservationRecord,
                    ),
                ):
                    pending_market_records.append(record)
                    if len(pending_market_records) >= MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE:
                        flush_market_observations()
                elif (
                    isinstance(record, BinancePublicMarketEvent) and record.closed_kline is not None
                ):
                    receipt = self._ingress.admit_closed_kline(record, committed_at=self._clock())
                    if getattr(receipt, "admitted", True):
                        observations_admitted += 1
                    while not stop_event.is_set() and ingress_items_processed < max_records:
                        entry = self._runtime.process_next(committed_at=self._clock())
                        if entry is None:
                            break
                        ingress_items_processed += 1
                        maybe_start_after_baseline()
                    drain_paper_outbox()
                    if stop_event.is_set():
                        stop_reason = (
                            "time_budget" if time_budget_expired.is_set() else "operator_stop"
                        )
                        break
                elif isinstance(record, BinanceGenerationClosed):
                    stop_reason = "generation_closed"
                    break
                elif isinstance(
                    record,
                    (
                        BinancePublicMarketEvent,
                        BinanceDepthSnapshotRecord,
                        BinanceConnectorIncident,
                    ),
                ):
                    # Other connector record forms (raw trades, direct BBO,
                    # snapshots and incidents) are not runtime ingress facts.
                    # An incident is a stop condition because no incident
                    # journal adapter is part of this bounded slice.
                    if isinstance(record, BinanceConnectorIncident):
                        raise RuntimeError(
                            "Binance connector incident requires operator review: "
                            f"{record.incident.kind}: {record.incident.detail}"
                        )
                else:
                    raise TypeError("connector emitted an unsupported record type")

                if records_seen >= max_records:
                    stop_reason = "record_budget"
                    flush_market_observations()
                    break
            else:
                stop_reason = "time_budget" if time_budget_expired.is_set() else "operator_stop"
            flush_market_observations()
            if stop_event.is_set() and stop_reason == "connector_exhausted":
                stop_reason = "time_budget" if time_budget_expired.is_set() else "operator_stop"
        finally:
            stop_event.set()
            timer.cancel()
            close = getattr(record_iterator, "close", None)
            try:
                if close is not None:
                    close()
            finally:
                if generation_bound:
                    # Ending a public generation always returns the durable
                    # runtime to its restart posture. A later run requires the
                    # same explicit recover/resume path as process restart.
                    self._runtime.recover(recovered_at=self._clock())

        return BinanceRunnerResult(
            records_seen=records_seen,
            observations_admitted=observations_admitted,
            ingress_items_processed=ingress_items_processed,
            stop_reason=stop_reason,
            paper_dispatches=paper_dispatches,
            start_confirmed=started_from_frozen,
            generation=active_generation,
        )


def _symbol_from_generation(generation: MarketDataGeneration) -> str:
    if not isinstance(generation, MarketDataGeneration):
        raise TypeError("safety source refresh requires a typed market-data generation")
    subscriptions = generation.subscriptions
    symbols = {
        value.split("@", 1)[0].upper()
        for value in subscriptions
        if isinstance(value, str) and "@" in value
    }
    if len(symbols) != 1:
        raise ValueError("safety source refresh requires one generation symbol")
    return next(iter(symbols))
