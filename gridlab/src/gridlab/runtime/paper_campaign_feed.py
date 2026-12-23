"""Bounded production-public feed fanout for local Paper grids."""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from datetime import timedelta

from gridlab.canonical.events import DomainTime
from gridlab.runtime import binance_public as public
from gridlab.runtime.market_data import MarketEventKind
from gridlab.runtime.paper_launch import _market_data_config, _market_policy


@dataclass(frozen=True, slots=True)
class FeedLimits:
    items: int = 4096
    bytes: int = 2 * 1024 * 1024
    overlap_entries: int = 4096

    def __post_init__(self):
        if any(
            type(n) is not int or n <= 0 for n in (self.items, self.bytes, self.overlap_entries)
        ):
            raise ValueError("positive Paper feed limits required")


@dataclass(slots=True)
class _Grid:
    symbol: str
    stop: threading.Event = field(default_factory=threading.Event)
    queue: deque = field(default_factory=deque)
    size: int = 0
    generation: str | None = None
    failure: str | None = None
    trade_at: DomainTime | None = None
    depth_at: DomainTime | None = None
    quiet: bool = True
    consumed_trade_at: DomainTime | None = None
    consumed_depth_at: DomainTime | None = None
    consumed_quiet: bool = True
    cursor: int | None = None
    page_identity: str | None = None
    page_position: int = -1
    websocket: OrderedDict = field(default_factory=OrderedDict)
    peak_items: int = 0
    peak_bytes: int = 0
    max_queue_latency_seconds: float = 0


class PaperCampaignFeed:
    """One public connector per symbol; the same records go to capture and FIFO."""

    def __init__(
        self,
        symbols: tuple[str, ...],
        *,
        clock,
        recorder,
        limits: FeedLimits = FeedLimits(),
        connector_factory=public.BinancePublicMarketDataConnector,
        monotonic=time.monotonic,
    ):
        if (
            len(symbols) not in (1, 2, 5)
            or len(set(symbols)) != len(symbols)
            or any(not s.isalnum() or not s.isupper() or not s.endswith("USDT") for s in symbols)
        ):
            raise ValueError("distinct USDT Paper symbols required")
        self._grids = {s: _Grid(s) for s in symbols}
        self._clock, self._recorder, self._limits = clock, recorder, limits
        self._factory, self._monotonic = connector_factory, monotonic
        self._policy = replace(
            _market_policy(), rest_poll_interval_seconds=1, rest_weight_budget_per_minute=240
        )
        self._lock = threading.RLock()
        self._threads: list[threading.Thread] = []

    def _fail(self, grid: _Grid, reason: str) -> None:
        grid.failure = grid.failure or reason
        grid.quiet = True
        grid.stop.set()

    def start(self) -> None:
        with self._lock:
            if self._threads:
                raise RuntimeError("Paper feed already started")
            for grid in self._grids.values():
                thread = threading.Thread(target=self._run, args=(grid,), daemon=True)
                self._threads.append(thread)
                thread.start()

    def _run(self, grid: _Grid) -> None:
        try:
            config = replace(
                _market_data_config(self._policy),
                symbol=grid.symbol,
                market_data_environment=public.BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC,
            )
            connector = self._factory(config, wall_clock=self._clock)
            for record in connector.records(stop_event=grid.stop, max_reconnects=0):
                if not self.accept(grid.symbol, record):
                    break
        except Exception as exc:
            with self._lock:
                self._fail(grid, f"connector failure: {type(exc).__name__}")
        finally:
            with self._lock:
                if not grid.stop.is_set():
                    self._fail(grid, "connector ended unexpectedly")

    def stop(self, *, timeout: float = 10) -> None:
        for grid in self._grids.values():
            grid.stop.set()
        deadline = self._monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0, deadline - self._monotonic()))
        if any(thread.is_alive() for thread in self._threads):
            raise TimeoutError("Paper feed shutdown exceeded deadline")

    def accept(self, symbol: str, record) -> bool:
        """Admit a connector record once. False freezes this grid until a new run."""
        with self._lock:
            grid = self._grids[symbol]
            if grid.stop.is_set():
                return False
            try:
                self._validate(grid, record)
                # The recorder sees the same object and order as the ingress queue.
                self._recorder(symbol, record)
                size = len(repr(record).encode("utf-8"))
                if len(grid.queue) >= self._limits.items or grid.size + size > self._limits.bytes:
                    raise ValueError("queue capacity exceeded")
                grid.queue.append((record, size, self._monotonic()))
                grid.size += size
                grid.peak_items = max(grid.peak_items, len(grid.queue))
                grid.peak_bytes = max(grid.peak_bytes, grid.size)
                return True
            except Exception as exc:
                self._fail(grid, f"record rejected: {type(exc).__name__}: {exc}")
                return False

    def _validate(self, grid: _Grid, record) -> None:
        if isinstance(record, public.BinanceGenerationStarted):
            gen = record.generation
            if (
                grid.generation is not None
                or gen.source_name != "binance-public"
                or gen.continuity != "new"
                or gen.predecessor_identity is not None
                or gen.ended_at is not None
                or not any(s.startswith(grid.symbol.lower() + "@") for s in gen.subscriptions)
                or any(not s.startswith(grid.symbol.lower() + "@") for s in gen.subscriptions)
            ):
                raise ValueError("invalid production generation")
            grid.generation = gen.source_identity
            return
        if grid.generation is None:
            raise ValueError("generation not started")
        if isinstance(record, public.BinancePublicMarketEvent):
            if (
                record.symbol != grid.symbol
                or record.generation_identity != grid.generation
                or hashlib.sha256(record.source_payload.encode()).hexdigest()
                != record.source_payload_sha256
            ):
                raise ValueError("market source binding or checksum mismatch")
            if record.kind is MarketEventKind.AGGREGATE_TRADE:
                trade = record.aggregate_trade
                if trade is None or trade.symbol != grid.symbol:
                    raise ValueError("invalid WebSocket aggregate")
                previous = grid.websocket.get(trade.aggregate_id)
                if previous is not None and previous != trade.normalized_content_identity:
                    raise ValueError("conflicting WebSocket aggregate")
                grid.websocket[trade.aggregate_id] = trade.normalized_content_identity
                while len(grid.websocket) > self._limits.overlap_entries:
                    grid.websocket.popitem(last=False)
            return
        if isinstance(record, public.BinanceDepthSnapshotRecord):
            if (
                record.generation_identity != grid.generation
                or record.snapshot.symbol != grid.symbol
            ):
                raise ValueError("depth snapshot binding mismatch")
            return
        if isinstance(record, public.BinanceAggregateTradeObservationRecord):
            trade = record.observation.aggregate_trade
            if (
                record.generation.source_identity != grid.generation
                or trade.symbol != grid.symbol
                or record.generation.source_name != "binance-public"
                or record.policy_identity != self._policy.identity
                or record.observation.endpoint != public.BINANCE_AGGREGATE_TRADES_REST_ENDPOINT
            ):
                raise ValueError("REST proof binding mismatch")
            matched = grid.websocket.get(trade.aggregate_id)
            observation = record.observation
            if grid.cursor is None and (
                matched is None
                or observation.requested_from_id is None
                or observation.requested_from_id > trade.aggregate_id
            ):
                raise ValueError("initial inclusive REST/WebSocket overlap missing")
            if matched is not None and matched != trade.normalized_content_identity:
                raise ValueError("REST/WebSocket aggregate conflict")
            if grid.cursor is not None:
                same_page = observation.page_identity == grid.page_identity
                if (
                    trade.aggregate_id <= grid.cursor
                    or (same_page and observation.page_position != grid.page_position + 1)
                    or (
                        not same_page
                        and (
                            observation.requested_from_id != grid.cursor + 1
                            or observation.page_position != 0
                        )
                    )
                ):
                    raise ValueError("REST aggregate cursor or page discontinuity")
            grid.cursor, grid.trade_at, grid.quiet = trade.aggregate_id, trade.trade_time, False
            grid.page_identity, grid.page_position = (
                observation.page_identity,
                observation.page_position,
            )
            return
        if isinstance(record, public.BinanceDepthDerivedBBOObservationRecord):
            if (
                record.generation.source_identity != grid.generation
                or record.observation.symbol != grid.symbol
                or record.policy_identity != self._policy.identity
            ):
                raise ValueError("depth observation binding mismatch")
            grid.depth_at = record.observation.received_time
            return
        if isinstance(record, public.BinanceConnectorIncident):
            if record.generation_identity != grid.generation:
                raise ValueError("incident generation mismatch")
            if record.fatal or record.incident.kind != "AGGREGATE_TRADE_SOURCE_QUIET":
                raise ValueError("connector incident")
            grid.quiet = True
            return
        if isinstance(record, public.BinanceGenerationClosed):
            raise ValueError("market generation closed")
        raise ValueError("unsupported connector record")

    def pop(self, symbol: str):
        with self._lock:
            grid = self._grids[symbol]
            if not grid.queue:
                return None
            record, size, queued = grid.queue.popleft()
            grid.size -= size
            if isinstance(record, public.BinanceAggregateTradeObservationRecord):
                grid.consumed_trade_at = record.observation.aggregate_trade.trade_time
                grid.consumed_quiet = False
            elif isinstance(record, public.BinanceDepthDerivedBBOObservationRecord):
                grid.consumed_depth_at = record.observation.received_time
            elif isinstance(record, public.BinanceConnectorIncident):
                grid.consumed_quiet = True
            grid.max_queue_latency_seconds = max(
                grid.max_queue_latency_seconds, self._monotonic() - queued
            )
            return record

    def status(self, symbol: str) -> dict:
        with self._lock:
            grid = self._grids[symbol]
            now = self._clock().value

            def fresh(at):
                return at is not None and -timedelta(
                    seconds=self._policy.max_exchange_future_skew_seconds
                ) <= now - at.value <= timedelta(seconds=3)

            return {
                "generation": grid.generation,
                "failure": grid.failure,
                "quiet": grid.quiet,
                "dispatch_ready": not grid.stop.is_set()
                and not grid.quiet
                and not grid.consumed_quiet
                and fresh(grid.consumed_trade_at)
                and fresh(grid.consumed_depth_at),
                "cursor": grid.cursor,
                "queued_items": len(grid.queue),
                "queued_bytes": grid.size,
                "capacity_items": self._limits.items,
                "capacity_bytes": self._limits.bytes,
                "peak_items": grid.peak_items,
                "peak_bytes": grid.peak_bytes,
                "max_queue_latency_seconds": grid.max_queue_latency_seconds,
            }
