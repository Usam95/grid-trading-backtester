from __future__ import annotations

from dataclasses import dataclass, field
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager, nullcontext
import math
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Protocol, TYPE_CHECKING

if TYPE_CHECKING:
    from gridlab.runtime.paper_campaign_coverage import PaperGridCoverage

from gridlab.canonical.events import DomainTime
from gridlab.canonical.safety import SafetyPosture
from gridlab.runtime.binance_ingress import BinancePublicMarketDataRuntimeIngress
from gridlab.runtime.binance_public import (
    BinanceAggregateTradeReconciliationPolicy,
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
from gridlab.runtime.contracts import RuntimeIngressItem
from gridlab.runtime.isolated import (
    MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE,
    CommandLifecycle,
    RuntimeOperatingBoundary,
    RuntimePhase,
    SQLiteModeIsolatedRuntime,
)
from gridlab.runtime.market_data import DepthDerivedBBOObservation, MarketDataGeneration
from gridlab.runtime.paper import PaperModeAdapter


# Let nearby depth and trade observations share a durable admission commit.
_PAPER_MARKET_BATCH_MAX_WAIT_SECONDS = 0.150
# Keep each Paper transaction short enough to recheck queued market freshness
# between slices of a reconciled aggregate-trade burst.
_PAPER_MARKET_BATCH_MAX_ITEMS = 48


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
    ) -> RuntimeIngressItem | None: ...

    def admit_transport_observation(
        self, item: RuntimeIngressItem, *, committed_at: DomainTime
    ) -> object: ...

    def admit_binance_safety_source_evidence(
        self,
        evidence: BinanceServerTimeEvidenceV1 | BinanceExchangeInfoEvidenceV1,
        *,
        generation: MarketDataGeneration,
        committed_at: DomainTime,
    ) -> object: ...


def _guarded_paper_dispatch(
    *, runtime, adapter, clock, stop_event, trade_is_current, enabled, guard_factory,
):
    """Recheck dispatch permission after acquiring an optional Paper account guard."""
    if guard_factory is None:
        at = clock()
        if stop_event.is_set() or not trade_is_current(at):
            return None
        return runtime.dispatch_next(adapter, dispatched_at=at)
    with guard_factory():
        if stop_event.is_set():
            return None
        at = clock()
        if not trade_is_current(at) or not enabled(runtime.projection()) or stop_event.is_set():
            return None
        return runtime.dispatch_next(adapter, dispatched_at=at)

@dataclass(frozen=True, slots=True)
class BinanceRunnerResult:
    records_seen: int
    observations_admitted: int
    ingress_items_processed: int
    stop_reason: str
    paper_dispatches: int = 0
    start_confirmed: bool = False
    generation: MarketDataGeneration | None = None
    pre_evidence_records_discarded: int = 0
    trade_freshness_pauses: int = 0
    trade_freshness_recoveries: int = 0


@dataclass(slots=True)
class BinanceTradeFreshnessCounters:
    pauses: int = 0
    recoveries: int = 0
    pause_events: list[dict[str, str | None]] = field(default_factory=list)
    coverage: PaperGridCoverage | None = None
    coverage_ended_at: DomainTime | None = None


class BinanceOperatingInterval:
    """Monotonic operating interval, ended before connector shutdown and recovery."""

    def __init__(
        self, *, clock: Callable[[], DomainTime], monotonic: Callable[[], float] = time.monotonic
    ) -> None:
        self._clock = clock
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self.started_at: DomainTime | None = None
        self.ended_at: DomainTime | None = None
        self.seconds = 0.0
        self._started_monotonic: float | None = None
        self.clock_domain: str | None = None
        self._valid = True

    def start(
        self,
        *,
        at: DomainTime | None = None,
        monotonic_seconds: float | None = None,
        clock_domain: str | None = None,
    ) -> None:
        with self._lock:
            if self.started_at is not None:
                raise RuntimeError("operating interval has already started")
            self.started_at = at if at is not None else self._clock()
            self._started_monotonic = (
                monotonic_seconds if monotonic_seconds is not None else self._monotonic()
            )
            self.clock_domain = clock_domain

    @property
    def certified(self) -> bool:
        with self._lock:
            return self._valid and self.clock_domain is not None and self.ended_at is not None

    def invalidate(self) -> None:
        with self._lock:
            self._valid = False

    def domain_time_at_monotonic(self, monotonic_seconds: float) -> DomainTime:
        """Project a durable monotonic instant into this interval's clock domain."""
        if not math.isfinite(monotonic_seconds):
            raise ValueError("operating boundary monotonic time must be finite")
        with self._lock:
            now = self._clock()
            current_monotonic = self._monotonic()
        if not math.isfinite(current_monotonic):
            raise ValueError("operating interval monotonic time must be finite")
        return DomainTime(
            now.value + timedelta(seconds=monotonic_seconds - current_monotonic)
        )

    def finish(
        self, *, at: DomainTime | None = None, monotonic_seconds: float | None = None
    ) -> None:
        with self._lock:
            if self._started_monotonic is None or self.ended_at is not None:
                return
            end = monotonic_seconds if monotonic_seconds is not None else self._monotonic()
            if end < self._started_monotonic:
                raise ValueError("operating boundary precedes START")
            self.ended_at = at if at is not None else self._clock()
            self.seconds = end - self._started_monotonic

    def elapsed(self) -> float:
        with self._lock:
            if self._started_monotonic is None:
                return 0.0
            return max(0.0, self._monotonic() - self._started_monotonic)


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
        paper_market_policy: BinanceAggregateTradeReconciliationPolicy | None = None,
        paper_dispatch_guard: Callable[[], AbstractContextManager] | None = None,
    ) -> None:
        self._connector = connector
        self._ingress = ingress
        self._runtime = runtime
        self._clock = clock
        if paper_adapter is not None and not isinstance(paper_adapter, PaperModeAdapter):
            raise TypeError("Paper dispatch requires the existing PaperModeAdapter")
        self._paper_adapter = paper_adapter
        if paper_dispatch_guard is not None and (paper_adapter is None or not callable(paper_dispatch_guard)):
            raise ValueError("Paper dispatch guard requires a local Paper adapter and context factory")
        self._paper_dispatch_guard = paper_dispatch_guard
        if paper_market_policy is not None and (
            paper_adapter is None or not paper_market_policy.pause_on_quiet_source
        ):
            raise ValueError("trade freshness pause requires the local Paper composition")
        self._paper_market_policy = paper_market_policy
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
        max_startup_seconds: float = 90.0,
        operating_interval: BinanceOperatingInterval | None = None,
        freshness_counters: BinanceTradeFreshnessCounters | None = None,
    ) -> BinanceRunnerResult:
        if operator_start_confirmed is not True:
            raise ValueError("explicit operator start confirmation is required")
        from multiprocessing.synchronize import Event as ProcessEvent

        if not isinstance(stop_event, (threading.Event, ProcessEvent)):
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
        if (
            isinstance(max_startup_seconds, bool)
            or not isinstance(max_startup_seconds, (int, float))
            or not math.isfinite(max_startup_seconds)
            or max_startup_seconds <= 0
        ):
            raise ValueError("max_startup_seconds must be finite and positive")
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
        boundary_reader = getattr(self._runtime, "operating_boundaries", None)
        boundary_cursor_reader = getattr(self._runtime, "operating_boundary_cursor", None)
        boundary_update_guard = getattr(self._runtime, "operating_boundary_guard", None)
        start_certifier = getattr(self._runtime, "operating_start_certificate", None)
        operation_freezer = getattr(self._runtime, "freeze_operation", None)
        if callable(boundary_reader) != callable(boundary_cursor_reader):
            raise TypeError("operating-boundary reader and cursor must be supplied together")
        boundary_cursor = boundary_cursor_reader() if callable(boundary_cursor_reader) else None
        initial_projection = self._runtime.projection()
        phase = initial_projection.runtime_phase
        if phase is not RuntimePhase.OPERATING and not (
            phase is RuntimePhase.FROZEN_READY and start_after_initial_baseline is not None
        ):
            raise RuntimeError(
                "runtime is not OPERATING; explicit recovery and resume are required"
            )

        records_seen = 0
        pre_evidence_records_discarded = 0
        deferred_records: list[object] = []
        observations_admitted = 0
        ingress_items_processed = 0
        paper_dispatches = 0
        stop_reason = "connector_exhausted"
        time_budget_expired = threading.Event()
        startup_budget_expired = threading.Event()
        runtime_disabled = threading.Event()
        interval = operating_interval or BinanceOperatingInterval(clock=self._clock)
        boundary_poll_lock = threading.RLock()
        boundary_watcher_stop = threading.Event()
        boundary_errors: list[Exception] = []
        boundary_pending = False

        def stop_for_time_budget() -> None:
            try:
                if market_policy is None:
                    poll_boundaries()
                    if runtime_disabled.is_set():
                        return
                    time_budget_expired.set()
                else:
                    # Close the runner-write gate before boundary polling so a
                    # new Paper transaction cannot enter in the gap before the
                    # freeze.
                    time_budget_expired.set()
                    poll_boundaries()
                if (
                    not runtime_disabled.is_set()
                    and interval.clock_domain is not None
                    and callable(operation_freezer)
                ):
                    with boundary_poll_lock:
                        if not runtime_disabled.is_set():
                            if not operation_freezer(stopped_at=self._clock()):
                                time_budget_expired.clear()
                            poll_boundaries()
            except Exception as exc:
                boundary_errors.append(exc)
            finally:
                stop_event.set()

        def stop_for_startup_budget() -> None:
            startup_budget_expired.set()
            stop_event.set()

        timer: threading.Timer | None = None
        startup_timer: threading.Timer | None = None
        record_iterator = None
        generation_bound = False
        active_generation: MarketDataGeneration | None = None
        last_safety_refresh: DomainTime | None = None
        started_from_frozen = False
        start_confirmed = False
        pending_market_records: list[
            BinanceAggregateTradeObservationRecord | BinanceDepthDerivedBBOObservationRecord
        ] = []
        market_batch_opened_at: float | None = None
        market_policy = self._paper_market_policy
        market_batch_size = (
            min(_PAPER_MARKET_BATCH_MAX_ITEMS, MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE)
            if market_policy is not None
            else min(8, MAX_ENGINEERING_PAPER_INGRESS_BATCH_SIZE)
        )

        @contextmanager
        def runtime_write_boundary():
            if market_policy is None:
                yield True
                return
            with boundary_poll_lock:
                yield not stop_event.is_set() and not time_budget_expired.is_set()

        def bind_generation(record: BinanceGenerationStarted) -> bool:
            with runtime_write_boundary() as can_write:
                if not can_write:
                    return False
                self._ingress.bind_generation(record)
                return True

        refresh_executor: ThreadPoolExecutor | None = None
        safety_refresh: Future[tuple[BinanceServerTimeEvidenceV1, BinanceExchangeInfoEvidenceV1]] | None = None
        last_processed_trade: DomainTime | None = None
        last_processed_depth_event: DomainTime | None = None
        last_processed_depth_received: DomainTime | None = None
        market_freshness_paused = False
        counters = freshness_counters or BinanceTradeFreshnessCounters()

        def pause_for_market_freshness(trigger: str, at: DomainTime, detail: str) -> None:
            nonlocal market_freshness_paused
            if market_freshness_paused:
                return
            market_freshness_paused = True
            with boundary_poll_lock:
                if boundary_cursor is not None:
                    poll_boundaries()
                if (
                    counters.coverage is not None
                    and interval.started_at is not None
                    and interval.ended_at is None
                ):
                    counters.coverage.pause(at)
                counters.pauses += 1
                if len(counters.pause_events) < 512:
                    counters.pause_events.append({
                        "trigger": trigger,
                        "observed_at": at.identity_payload(),
                        "last_processed_trade_at": (
                            last_processed_trade.identity_payload() if last_processed_trade else None
                        ),
                        "last_processed_depth_event_at": (
                            last_processed_depth_event.identity_payload()
                            if last_processed_depth_event else None
                        ),
                        "last_processed_depth_received_at": (
                            last_processed_depth_received.identity_payload()
                            if last_processed_depth_received else None
                        ),
                        "detail": detail,
                    })
                if interval.started_at is not None and interval.ended_at is None:
                    # The wall-time watchdog keeps running, but a paused run cannot
                    # certify the requested uninterrupted operating duration.
                    interval.invalidate()
                    interval.finish()

        def trade_is_current(at: DomainTime) -> bool:
            if market_policy is None:
                return True
            if (
                last_processed_trade is None
                or last_processed_depth_event is None
                or last_processed_depth_received is None
                or market_freshness_paused
            ):
                return False
            trade_age = (at.value - last_processed_trade.value).total_seconds()
            if not -market_policy.max_exchange_future_skew_seconds <= trade_age <= (
                market_policy.max_last_reconciled_aggregate_age_seconds
            ):
                pause_for_market_freshness(
                    "dispatch_trade_age", at, f"signed_age_seconds={trade_age:.6f}"
                )
                return False
            depth_event_age = (at.value - last_processed_depth_event.value).total_seconds()
            depth_receive_age = (at.value - last_processed_depth_received.value).total_seconds()
            if (
                depth_event_age > market_policy.max_depth_event_age_seconds
                or depth_receive_age > market_policy.max_depth_receive_age_seconds
                or depth_event_age < -market_policy.max_exchange_future_skew_seconds
                or depth_receive_age < -market_policy.max_exchange_future_skew_seconds
            ):
                pause_for_market_freshness(
                    "dispatch_depth_age",
                    at,
                    f"event_age_seconds={depth_event_age:.6f}; "
                    f"receive_age_seconds={depth_receive_age:.6f}",
                )
                return False
            return True

        def current_market_inputs(at: DomainTime) -> bool:
            if (
                last_processed_trade is None
                or last_processed_depth_event is None
                or last_processed_depth_received is None
            ):
                return False
            trade_age = (at.value - last_processed_trade.value).total_seconds()
            depth_event_age = (at.value - last_processed_depth_event.value).total_seconds()
            depth_receive_age = (at.value - last_processed_depth_received.value).total_seconds()
            return (
                -market_policy.max_exchange_future_skew_seconds <= trade_age
                <= market_policy.max_last_reconciled_aggregate_age_seconds
                and -market_policy.max_exchange_future_skew_seconds <= depth_event_age
                <= market_policy.max_depth_event_age_seconds
                and -market_policy.max_exchange_future_skew_seconds <= depth_receive_age
                <= market_policy.max_depth_receive_age_seconds
            )

        def note_processed_market_observation(entry) -> None:
            nonlocal last_processed_trade, last_processed_depth_event
            nonlocal last_processed_depth_received
            nonlocal market_freshness_paused
            if market_policy is None:
                return
            with boundary_poll_lock:
                with (
                    boundary_update_guard()
                    if callable(boundary_update_guard)
                    else nullcontext()
                ):
                    item = getattr(entry, "item", None)
                    trade_record = getattr(item, "aggregate_trade_observation", None)
                    if trade_record is not None:
                        last_processed_trade = trade_record.observation.aggregate_trade.trade_time
                    market_event = getattr(item, "market_event", None)
                    if isinstance(market_event, DepthDerivedBBOObservation):
                        last_processed_depth_event = market_event.event_time
                        last_processed_depth_received = market_event.received_time
                    # The durable boundary can be committed while a batch is being
                    # processed. Apply it before this later observation advances the
                    # per-grid coverage clock. The SQLite guard also prevents an
                    # external Paper freeze from committing between this read and
                    # the in-memory coverage update.
                    if boundary_cursor is not None:
                        poll_boundaries()
                    observed = self._clock()
                    coverage_open = interval.started_at is not None and interval.ended_at is None
                    if current_market_inputs(observed) and coverage_open:
                        if counters.coverage is not None:
                            counters.coverage.observe(observed, last_processed_trade)
                    if market_freshness_paused and current_market_inputs(observed):
                        market_freshness_paused = False
                        counters.recoveries += 1

        def enabled(projection) -> bool:
            return (
                projection.runtime_phase is RuntimePhase.OPERATING
                and not getattr(projection, "dispatch_interlock_active", False)
                and getattr(projection, "safety_posture", None)
                not in {
                    SafetyPosture.FROZEN,
                    SafetyPosture.TERMINAL_LIQUIDATION,
                    SafetyPosture.CLOSED,
                }
            )

        def begin_operating(boundary: RuntimeOperatingBoundary | None = None) -> None:
            nonlocal timer, boundary_cursor
            if startup_timer is not None:
                startup_timer.cancel()
            with boundary_poll_lock:
                if callable(start_certifier) and (
                    start_after_initial_baseline is not None or boundary_cursor
                ):
                    boundary = start_certifier()
                    if (
                        boundary.observed_at is None
                        or boundary.monotonic_seconds is None
                        or not boundary.clock_domain
                    ):
                        raise RuntimeError("operating START certificate is incomplete")
                    boundary_cursor = boundary.sequence
                interval.start(
                    at=boundary.observed_at if boundary is not None else None,
                    monotonic_seconds=boundary.monotonic_seconds if boundary is not None else None,
                    clock_domain=boundary.clock_domain if boundary is not None else None,
                )
                if counters.coverage is not None:
                    started = self._clock()
                    counters.coverage.start(started)
                    if market_freshness_paused:
                        counters.coverage.pause(started)
                if market_freshness_paused:
                    interval.invalidate()
                    interval.finish()
            if stop_event.is_set():
                if boundary_cursor is None:
                    interval.finish()
                return
            remaining = max(0.0, float(max_seconds) - interval.elapsed())
            if remaining == 0:
                stop_for_time_budget()
                return
            timer = threading.Timer(remaining, stop_for_time_budget)
            timer.start()

        def observe(projection) -> None:
            if interval.started_at is not None and not enabled(projection):
                if boundary_cursor is not None:
                    poll_boundaries()
                else:
                    with boundary_poll_lock:
                        pause_coverage_at_freeze(self._clock())
                        interval.finish()
                        runtime_disabled.set()
                        if market_policy is None:
                            stop_event.set()

        def poll_boundaries() -> None:
            nonlocal boundary_cursor, boundary_pending
            if boundary_cursor is None:
                return
            assert callable(boundary_reader)
            with boundary_poll_lock:
                while True:
                    boundaries = boundary_reader(after_sequence=boundary_cursor)
                    boundary_pending = False
                    if not boundaries:
                        return
                    for boundary in boundaries:
                        if boundary.enabled and callable(start_certifier):
                            boundary_cursor = boundary.sequence
                            continue
                        if boundary.observed_at is None or boundary.monotonic_seconds is None:
                            boundary_pending = True
                            if not boundary.enabled:
                                runtime_disabled.set()
                                if market_policy is None:
                                    stop_event.set()
                            return
                        boundary_cursor = boundary.sequence
                        if boundary.enabled:
                            if interval.started_at is None:
                                begin_operating(boundary)
                        else:
                            if stop_event.is_set() and interval.ended_at is None:
                                interval.invalidate()
                            if (
                                interval.clock_domain is not None
                                and boundary.clock_domain != interval.clock_domain
                            ):
                                raise RuntimeError("operating-boundary clock domain mismatch")
                            pause_coverage_at_freeze(
                                interval.domain_time_at_monotonic(boundary.monotonic_seconds)
                            )
                            interval.finish(
                                at=boundary.observed_at,
                                monotonic_seconds=boundary.monotonic_seconds,
                            )
                            runtime_disabled.set()
                            if market_policy is None:
                                stop_event.set()
                    if len(boundaries) < 64:
                        return

        def watch_boundaries() -> None:
            try:
                with (
                    self._runtime.operating_boundary_reader()
                    if isinstance(self._runtime, SQLiteModeIsolatedRuntime)
                    else nullcontext()
                ):
                    while not boundary_watcher_stop.wait(0.05):
                        poll_boundaries()
            except Exception as exc:
                boundary_errors.append(exc)
                stop_event.set()

        def stopping_reason() -> str:
            if runtime_disabled.is_set() and market_policy is not None:
                return "runtime_disabled"
            if time_budget_expired.is_set():
                return "time_budget"
            if runtime_disabled.is_set():
                return "runtime_disabled"
            if startup_budget_expired.is_set():
                return "startup_time_budget"
            return "operator_stop"

        def pause_coverage_at_freeze(at: DomainTime) -> None:
            with boundary_poll_lock:
                if (
                    counters.coverage is not None
                    and interval.started_at is not None
                    and interval.ended_at is None
                ):
                    counters.coverage.pause(at)

        if phase is RuntimePhase.OPERATING:
            if not enabled(initial_projection):
                raise RuntimeError("runtime is interlocked and cannot begin operation")
            initial_boundary = None
            if boundary_cursor and not callable(start_certifier):
                assert callable(boundary_reader)
                previous = boundary_reader(after_sequence=boundary_cursor - 1)
                if (
                    not previous
                    or previous[0].sequence != boundary_cursor
                    or not previous[0].enabled
                    or previous[0].observed_at is None
                    or previous[0].monotonic_seconds is None
                ):
                    raise RuntimeError("operating runtime has no finalized START boundary")
                initial_boundary = previous[0]
            begin_operating(initial_boundary)
        else:
            startup_timer = threading.Timer(float(max_startup_seconds), stop_for_startup_budget)
            startup_timer.start()
        boundary_watcher = None
        if boundary_cursor is not None:
            boundary_watcher = threading.Thread(target=watch_boundaries, daemon=True)
            boundary_watcher.start()

        def drain_paper_outbox(projection=None) -> None:
            nonlocal ingress_items_processed, paper_dispatches
            adapter = self._paper_adapter
            if adapter is None or not generation_bound:
                return
            current = projection if market_policy is not None and projection is not None else (
                self._runtime.projection()
            )
            if not enabled(current):
                return
            command_states = getattr(current, "command_states", None)
            if market_policy is not None and command_states is not None and not any(
                command.lifecycle is CommandLifecycle.DISPATCH_READY for command in command_states
            ):
                return
            while (
                not stop_event.is_set()
                and not time_budget_expired.is_set()
                and paper_dispatches < max_records
                and ingress_items_processed < max_records
            ):
                acknowledgement = _guarded_paper_dispatch(
                    runtime=self._runtime, adapter=adapter, clock=self._clock,
                    stop_event=stop_event, trade_is_current=trade_is_current, enabled=enabled,
                    guard_factory=self._paper_dispatch_guard,
                )
                if acknowledgement is None:
                    return
                paper_dispatches += 1
                self._runtime.admit_transport_observation(
                    acknowledgement, committed_at=self._clock()
                )
                while (
                    not stop_event.is_set()
                    and not time_budget_expired.is_set()
                    and ingress_items_processed < max_records
                ):
                    entry = self._runtime.process_next(committed_at=self._clock())
                    if entry is None:
                        break
                    ingress_items_processed += 1
                    observe(getattr(entry, "projection", None) or self._runtime.projection())

        def maybe_start_after_baseline() -> None:
            nonlocal start_confirmed, started_from_frozen
            callback = start_after_initial_baseline
            if (
                callback is None
                or start_confirmed
                or stop_event.is_set()
                or time_budget_expired.is_set()
            ):
                return
            projection = self._runtime.projection()
            if projection.runtime_phase is RuntimePhase.OPERATING:
                start_confirmed = True
                if boundary_cursor is not None:
                    poll_boundaries()
                return
            if getattr(projection, "paper_initial_risk_baseline", None) is None:
                return
            callback(self._clock())
            if not enabled(self._runtime.projection()):
                raise RuntimeError(
                    "Paper START callback returned without an enabled OPERATING runtime"
                )
            start_confirmed = True
            started_from_frozen = True
            if callable(start_certifier):
                begin_operating()
            elif boundary_cursor is not None:
                poll_boundaries()
                if interval.started_at is None:
                    raise RuntimeError("Paper START has no finalized operating boundary")
            else:
                begin_operating()

        def _flush_market_observations(*, allow_paper_dispatch: bool = True) -> None:
            nonlocal observations_admitted, ingress_items_processed, market_batch_opened_at
            if not pending_market_records:
                return
            if market_policy is not None and (stop_event.is_set() or time_budget_expired.is_set()):
                # These observations are still volatile. A shutdown must
                # not start a new admission or process stale buffered data.
                pending_market_records.clear()
                market_batch_opened_at = None
                return
            batch = tuple(pending_market_records)
            pending_market_records.clear()
            market_batch_opened_at = None
            latest_projection = None

            if market_policy is not None:
                observed_at = self._clock()
                now = observed_at.value
                fresh_batch = []
                for record in batch:
                    if isinstance(record, BinanceDepthDerivedBBOObservationRecord):
                        observation = record.observation
                        event_age = (now - observation.event_time.value).total_seconds()
                        receive_age = (now - observation.received_time.value).total_seconds()
                        if (
                            event_age > market_policy.max_depth_event_age_seconds
                            or receive_age > market_policy.max_depth_receive_age_seconds
                            or event_age < -market_policy.max_exchange_future_skew_seconds
                            or receive_age < -market_policy.max_exchange_future_skew_seconds
                        ):
                            pause_for_market_freshness(
                                "depth_admission_age",
                                observed_at,
                                f"event_age_seconds={event_age:.6f}; "
                                f"receive_age_seconds={receive_age:.6f}",
                            )
                            # The campaign recorder already retained the source frame;
                            # only the expired normalized decision input is excluded.
                            continue
                    fresh_batch.append(record)
                batch = tuple(fresh_batch)
                if not batch:
                    return

            admit_batch = getattr(self._ingress, "admit_batch", None)
            if callable(admit_batch):
                receipts = tuple(admit_batch(batch, clock=self._clock))
            else:
                receipts = tuple(
                    self._ingress.admit(record, committed_at=self._clock()) for record in batch
                )
            admitted_count = sum(
                bool(getattr(receipt, "admitted", True)) for receipt in receipts
            )
            observations_admitted += admitted_count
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
            batch_limit = min(admitted_count, remaining_items)
            if batch_limit > 0:
                was_operating = interval.started_at is not None
                process_batch = getattr(self._runtime, "process_next_batch", None)
                if callable(process_batch) and (was_operating or market_policy is None):
                    entries = tuple(process_batch(max_items=batch_limit, clock=self._clock))
                else:
                    processed_entries = []
                    for _ in range(batch_limit if market_policy is not None else remaining_items):
                        entry = self._runtime.process_next(committed_at=self._clock())
                        if entry is None:
                            break
                        processed_entries.append(entry)
                        if market_policy is not None:
                            # Confirm START at the baseline boundary, before a
                            # later market row can advance the seed snapshot.
                            maybe_start_after_baseline()
                    entries = tuple(processed_entries)
                ingress_items_processed += len(entries)
                if entries:
                    latest_projection = getattr(entries[-1], "projection", None)
                if allow_paper_dispatch:
                    for entry in entries:
                        note_processed_market_observation(entry)
                if was_operating:
                    for entry in entries:
                        projection = getattr(entry, "projection", None)
                        if projection is not None:
                            observe(projection)
                            if runtime_disabled.is_set():
                                break
                elif market_policy is None:
                    maybe_start_after_baseline()
            # The recorder has already retained the source observation. If a
            # Paper run is frozen, a refused normalized observation cannot
            # dispatch and must not end the still-authorized capture interval.
            if refusal is not None and not (
                market_policy is not None and runtime_disabled.is_set()
            ):
                raise RuntimeError(
                    "Binance market-data ingress batch was refused by runtime backpressure"
                )
            if allow_paper_dispatch:
                drain_paper_outbox(latest_projection)

        def flush_market_observations(*, allow_paper_dispatch: bool = True) -> None:
            nonlocal market_batch_opened_at
            # The deadline timer freezes on another thread. Keep each bounded
            # Paper admission/processing slice and its local dispatch writes
            # on the same side of that durable boundary. If the deadline fired
            # while this caller waited, leave the captured but unadmitted rows
            # out of the runtime journal.
            with runtime_write_boundary() as can_write:
                if not can_write:
                    pending_market_records.clear()
                    market_batch_opened_at = None
                    return
                _flush_market_observations(allow_paper_dispatch=allow_paper_dispatch)

        def _admit_safety_evidence(
            evidence: tuple[BinanceServerTimeEvidenceV1, BinanceExchangeInfoEvidenceV1],
        ) -> None:
            nonlocal last_safety_refresh, ingress_items_processed
            assert active_generation is not None
            for item in evidence:
                self._runtime.admit_binance_safety_source_evidence(
                    item, generation=active_generation, committed_at=self._clock()
                )
                while not stop_event.is_set():
                    entry = self._runtime.process_next(committed_at=self._clock())
                    if entry is None:
                        break
                    ingress_items_processed += 1
                    if interval.started_at is not None:
                        observe(getattr(entry, "projection", None) or self._runtime.projection())
                    maybe_start_after_baseline()
            last_safety_refresh = evidence[0].received_at if market_policy is not None else self._clock()

        def admit_safety_evidence(
            evidence: tuple[BinanceServerTimeEvidenceV1, BinanceExchangeInfoEvidenceV1],
        ) -> None:
            with runtime_write_boundary() as can_write:
                if can_write:
                    _admit_safety_evidence(evidence)

        def process_closed_kline(record: BinancePublicMarketEvent) -> bool:
            nonlocal observations_admitted, ingress_items_processed
            with runtime_write_boundary() as can_write:
                if not can_write:
                    return False
                receipt = self._ingress.admit_closed_kline(
                    record, committed_at=self._clock()
                )
                if getattr(receipt, "admitted", True):
                    observations_admitted += 1
                while (
                    not stop_event.is_set()
                    and not time_budget_expired.is_set()
                    and ingress_items_processed < max_records
                ):
                    entry = self._runtime.process_next(committed_at=self._clock())
                    if entry is None:
                        break
                    ingress_items_processed += 1
                    if interval.started_at is not None:
                        observe(
                            getattr(entry, "projection", None) or self._runtime.projection()
                        )
                    maybe_start_after_baseline()
                drain_paper_outbox()
                return True

        def collect_safety_source(symbol: str):
            collector = self._safety_source_collector
            assert collector is not None
            return collector.collect_server_time(), collector.collect_exchange_info(symbol=symbol)

        def refresh_safety_source() -> None:
            collector = self._safety_source_collector
            if collector is None:
                return
            assert active_generation is not None
            symbol = _symbol_from_generation(active_generation)
            admit_safety_evidence(collect_safety_source(symbol))

        def poll_safety_refresh() -> None:
            nonlocal refresh_executor, safety_refresh
            if safety_refresh is not None:
                if safety_refresh.done():
                    # Check failures before letting the current market batch dispatch.
                    evidence = safety_refresh.result()
                    flush_market_observations()
                    admit_safety_evidence(evidence)
                    safety_refresh = None
                return
            if (
                self._safety_source_collector is None
                or last_safety_refresh is None
                or self._safety_source_refresh_interval is None
                or self._clock().value - last_safety_refresh.value
                < self._safety_source_refresh_interval
            ):
                return
            if market_policy is None:
                refresh_safety_source()
                return
            assert active_generation is not None
            if refresh_executor is None:
                refresh_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="paper-safety")
            safety_refresh = refresh_executor.submit(
                collect_safety_source, _symbol_from_generation(active_generation)
            )

        def refresh_safety_source_while_draining() -> None:
            # The first safety collection is blocking public REST. Collect it on a
            # worker while this thread keeps draining the connector, so the
            # bounded frame buffer cannot overflow. Market observations that
            # arrive before any safety evidence exists cannot be admitted
            # canonically and are counted as discarded pre-start records.
            nonlocal pre_evidence_records_discarded
            collector = self._safety_source_collector
            if collector is None:
                return
            assert active_generation is not None
            assert record_iterator is not None
            symbol = _symbol_from_generation(active_generation)
            outcome: list[tuple[BinanceServerTimeEvidenceV1, BinanceExchangeInfoEvidenceV1]] = []
            failure: list[BaseException] = []

            def collect() -> None:
                try:
                    outcome.append(collect_safety_source(symbol))
                except BaseException as exc:
                    failure.append(exc)

            worker = threading.Thread(target=collect, name="binance-safety-source", daemon=True)
            worker.start()
            while worker.is_alive() and not stop_event.is_set():
                try:
                    record = next(record_iterator)
                except StopIteration:
                    break
                if isinstance(
                    record,
                    (
                        BinanceAggregateTradeObservationRecord,
                        BinanceDepthDerivedBBOObservationRecord,
                    ),
                ):
                    pre_evidence_records_discarded += 1
                elif not (
                    isinstance(record, BinancePublicMarketEvent) and record.closed_kline is None
                ):
                    deferred_records.append(record)
            worker.join()
            if failure:
                raise failure[0]
            if outcome:
                admit_safety_evidence(outcome[0])

        try:
            if initial_generation is not None:
                assert records is not None
                if bind_generation(BinanceGenerationStarted(initial_generation)):
                    active_generation = initial_generation
                    generation_bound = True
                    record_iterator = iter(records)
                    refresh_safety_source_while_draining()
                    maybe_start_after_baseline()
                else:
                    record_iterator = iter(())
            else:
                record_iterator = iter(
                    self._connector.records(stop_event=stop_event, max_reconnects=0)
                )
            while not stop_event.is_set():
                try:
                    record = deferred_records.pop(0) if deferred_records else next(record_iterator)
                except StopIteration:
                    flush_market_observations()
                    break
                if market_policy is not None and stop_event.is_set():
                    stop_reason = stopping_reason()
                    break
                records_seen += 1
                if (
                    market_policy is not None
                    and isinstance(record, BinanceConnectorIncident)
                    and not record.fatal
                    and record.incident.kind == "AGGREGATE_TRADE_SOURCE_QUIET"
                    and active_generation is not None
                    and record.generation_identity == active_generation.source_identity
                ):
                    pause_for_market_freshness(
                        "reconciliation_quiet", self._clock(), record.incident.detail
                    )
                    flush_market_observations(allow_paper_dispatch=False)
                    last_processed_trade = None
                    continue
                wire_only = (
                    market_policy is not None
                    and isinstance(record, BinancePublicMarketEvent)
                    and record.closed_kline is None
                )
                if (not wire_only and not isinstance(
                    record,
                    (
                        BinanceAggregateTradeObservationRecord,
                        BinanceDepthDerivedBBOObservationRecord,
                    ),
                )) or (
                    market_policy is not None
                    and market_batch_opened_at is not None
                    and time.monotonic() - market_batch_opened_at >= _PAPER_MARKET_BATCH_MAX_WAIT_SECONDS
                ):
                    flush_market_observations()
                if generation_bound and not isinstance(record, BinanceGenerationStarted):
                    poll_safety_refresh()
                if isinstance(record, BinanceGenerationStarted):
                    if generation_bound:
                        raise RuntimeError(
                            "connector started a second generation; reconnect requires operator review"
                        )
                    if not bind_generation(record):
                        stop_reason = stopping_reason()
                        break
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
                    if not pending_market_records and market_policy is not None:
                        market_batch_opened_at = time.monotonic()
                    pending_market_records.append(record)
                    # Preserve the first guarded dispatch opportunity. A later
                    # row in the same batch can otherwise freeze an intent
                    # before its simulator acknowledgement can be processed.
                    opening_grid = self._paper_dispatch_guard is not None and not paper_dispatches
                    if opening_grid or len(pending_market_records) >= market_batch_size or (
                        market_freshness_paused
                        and isinstance(record, BinanceAggregateTradeObservationRecord)
                    ):
                        flush_market_observations()
                elif (
                    isinstance(record, BinancePublicMarketEvent) and record.closed_kline is not None
                ):
                    if not process_closed_kline(record):
                        stop_reason = stopping_reason()
                        break
                    if stop_event.is_set():
                        stop_reason = stopping_reason()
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
                stop_reason = stopping_reason()
            flush_market_observations()
            poll_boundaries()
            if stop_event.is_set() and stop_reason == "connector_exhausted":
                stop_reason = stopping_reason()
        finally:
            if refresh_executor is not None:
                refresh_executor.shutdown(wait=False, cancel_futures=True)
            if timer is not None:
                timer.cancel()
                join = getattr(timer, "join", None)
                if callable(join) and timer is not threading.current_thread():
                    join()
            if startup_timer is not None:
                startup_timer.cancel()
            if boundary_cursor is None:
                interval.finish()
            close = getattr(record_iterator, "close", None)
            try:
                if interval.clock_domain is not None:
                    if sys.exc_info()[0] is not None:
                        interval.invalidate()
                    poll_boundaries()
                    if not stop_event.is_set() and callable(operation_freezer):
                        with boundary_poll_lock:
                            operation_freezer(stopped_at=self._clock())
                            poll_boundaries()
                    elif stop_event.is_set() and not (
                        runtime_disabled.is_set() or time_budget_expired.is_set()
                    ):
                        interval.invalidate()
            finally:
                stop_event.set()
                try:
                    if generation_bound:
                        if counters.coverage is not None and interval.started_at is not None:
                            counters.coverage_ended_at = self._clock()
                        self._runtime.recover(recovered_at=self._clock())
                finally:
                    boundary_watcher_stop.set()
                    if boundary_watcher is not None:
                        boundary_watcher.join()
                    try:
                        poll_boundaries()
                        if boundary_errors:
                            raise RuntimeError(
                                "operating-boundary observation failed"
                            ) from boundary_errors[0]
                        if boundary_pending:
                            raise RuntimeError("operating-boundary timing evidence is incomplete")
                        if (
                            boundary_cursor is not None
                            and interval.started_at is not None
                            and interval.ended_at is None
                        ):
                            raise RuntimeError(
                                "operation ended without a durable disabled boundary"
                            )
                    finally:
                        if close is not None:
                            close()

        if (
            stop_reason == "connector_exhausted"
            and (time_budget_expired.is_set() or startup_budget_expired.is_set())
        ):
            stop_reason = stopping_reason()

        return BinanceRunnerResult(
            records_seen=records_seen,
            observations_admitted=observations_admitted,
            ingress_items_processed=ingress_items_processed,
            stop_reason=stop_reason,
            paper_dispatches=paper_dispatches,
            start_confirmed=started_from_frozen,
            generation=active_generation,
            pre_evidence_records_discarded=pre_evidence_records_discarded,
            trade_freshness_pauses=counters.pauses,
            trade_freshness_recoveries=counters.recoveries,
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
