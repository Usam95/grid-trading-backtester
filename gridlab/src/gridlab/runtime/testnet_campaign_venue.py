"""Shared real-I/O composition for a multi-grid Spot Testnet campaign.

This module supplies bounded venue observations and per-grid write adapters;
the campaign coordinator remains the sole owner of state and lifecycle.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import timedelta
import queue
import threading
import time
from types import SimpleNamespace
import uuid
from typing import Any, Protocol, runtime_checkable

from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BinanceGenerationClosed,
    BinanceGenerationStarted,
    BinancePublicMarketEvent,
    BinanceConnectorIncident,
    BinancePublicKlineReadUnavailable,
    BinancePublicProtocolError,
)
from gridlab.runtime.market_data import BestBidOffer
from gridlab.runtime.clock_ports import ClockCalibration
from gridlab.runtime.testnet import (
    BinanceTestnetCredential,
    TestnetGeneration,
    TestnetGenerationLedger,
    TestnetPlanPreview,
    testnet_account_marker_from_rest_snapshot,
)
from gridlab.runtime.contracts import AdapterDispatchResult, ManagedCommandIntent
from gridlab.runtime.testnet_application import (
    TestnetApplicationConfig,
    TestnetKlineBootstrap,
    TestnetMarketPumpUnavailable,
    TestnetMarketReconnectExhausted,
    _TestnetMarketRecordPump,
    _create_testnet_rest_api,
    _observed_testnet_clock_evidence,
    _read_testnet_clock_evidence,
    _start_testnet_read_task,
    TestnetKlineOverlapConflict,
    reconcile_testnet_kline_overlap,
)
from gridlab.runtime.testnet_identity import TestnetAccountMarker
from gridlab.runtime.testnet_private_api import TestnetRestEvidence
from gridlab.runtime.testnet_campaign_dispatch import (
    TestnetCampaignAuthorization,
    TestnetCampaignPreviewSet,
    TestnetDispatchAdapter,
    TestnetPlanConsequenceAuthorization,
    TestnetGridDispatchRoute,
)
from gridlab.runtime.testnet_profiles import TestnetGridProfile
from gridlab.runtime.testnet_rules import (
    TestnetDiscoveryError,
    testnet_exchange_info_source,
    venue_rules_from_exchange_info,
)
from gridlab.runtime.testnet_symbol_decisions import (
    TestnetClosedCandleWindow,
    TestnetSymbolVenueRules,
)
from gridlab.runtime.testnet_transport import (
    CampaignReadTransport,
    TestnetRestTransport,
    TestnetStreamTransportError,
    WebsocketsTestnetUserStreamTransport,
)
from gridlab.runtime.testnet_user_stream import (
    BinanceSpotTestnetUserDataStreamClient,
    TestnetUserDataStreamConnection,
    TestnetUserDataStreamSupervisor,
    TestnetUserStreamInterrupted,
)
from gridlab.runtime.testnet_clock import TestnetClockUnavailable


MAX_QUOTE_AGE = timedelta(seconds=5)
MAX_KLINE_RECEIPT_AGE = timedelta(seconds=15)
MAX_KLINE_CLOSE_AGE = timedelta(seconds=75)
_MAX_PRIVATE_LIVENESS_AGE = timedelta(seconds=30)
_CLOCK_CHECK_SECONDS = 12.0
_MIN_CLOCK_CHECK_SECONDS = 1.0


@runtime_checkable
class _CampaignRestApi(Protocol):
    def server_time(self) -> TestnetRestEvidence: ...
    def account(self) -> TestnetRestEvidence: ...
    def open_orders(self, *, symbol: str | None = None) -> TestnetRestEvidence: ...
    def exchange_info(self, *, symbol: str | None = None) -> TestnetRestEvidence: ...
    def my_trades(
        self,
        *,
        symbol: str,
        order_id: int | None = None,
        from_id: int | None = None,
        limit: int = 1000,
    ) -> TestnetRestEvidence: ...


@runtime_checkable
class _MarketRecordPump(Protocol):
    def poll(self, *, timeout_seconds: float) -> object | None: ...
    def close(self) -> None: ...


class _ConnectablePrivateClient(Protocol):
    def connect(self) -> TestnetUserDataStreamConnection: ...


class _CampaignCredential(Protocol):
    @property
    def api_key(self) -> str: ...
    @property
    def api_secret(self) -> str: ...


@dataclass(slots=True, repr=False)
class _UserStreamCredential:
    api_key: str
    api_secret: str


def _utc_now() -> DomainTime:
    from datetime import datetime, timezone

    return DomainTime(datetime.now(tz=timezone.utc))


@dataclass(frozen=True, slots=True)
class TestnetCampaignProposalInputs:
    candles: TestnetClosedCandleWindow | None
    rules: TestnetSymbolVenueRules
    best_bid_offer: BestBidOffer | None
    refusal_reason: str | None = None


@dataclass(frozen=True, slots=True)
class TestnetPrivateGap:
    gap_id: str
    observed_at: DomainTime
    reason: str

    @property
    def detected_at(self) -> DomainTime:
        return self.observed_at


@dataclass(frozen=True, slots=True)
class TestnetPrivateOverlap:
    gap_id: str
    account: TestnetRestEvidence
    open_orders: TestnetRestEvidence
    my_trades: Mapping[str, TestnetRestEvidence]
    account_marker: TestnetAccountMarker


@dataclass(frozen=True, slots=True)
class TestnetCampaignMarketEvent:
    kind: str
    symbol: str
    recorded_at: DomainTime
    generation_identity: str | None = None
    cause: str | None = None
    reason: str | None = None
    prior_event: BinancePublicMarketEvent | None = None
    replacement_event: BinancePublicMarketEvent | None = None
    source_record: object | None = None
    details: Mapping[str, object] | None = None


class _CampaignPrivateConnection:
    """Observe matched protocol Pongs even during a quiet authenticated stream."""

    def __init__(
        self,
        connection,
        observed: Callable[[], None],
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self._connection, self._observed, self._monotonic = connection, observed, monotonic
        self._probe = getattr(connection, "begin_liveness_probe", None)
        self._ack = None
        self._next_probe = monotonic() + 10
        self._probe_deadline = 0.0

    def receive(self):
        now = self._monotonic()
        if self._ack is not None:
            if self._ack.is_set():
                self._observed()
                self._ack = None
            elif now >= self._probe_deadline:
                raise TestnetStreamTransportError(
                    "Testnet private liveness probe was not acknowledged"
                )
        if self._probe is not None and self._ack is None and now >= self._next_probe:
            self._ack = self._probe()
            self._next_probe = now + 10
            self._probe_deadline = now + 5
        return self._connection.receive()

    def close(self) -> None:
        self._connection.close()


class _AcknowledgedStreamClient(BinanceSpotTestnetUserDataStreamClient):
    """Publish readiness only after the signed subscription response is valid."""

    def __init__(
        self,
        credential: _CampaignCredential,
        ready: threading.Event,
        clock: Callable[[], DomainTime],
        *,
        delegate: _ConnectablePrivateClient | None = None,
    ) -> None:
        stream_credential = (
            _UserStreamCredential("", "")
            if delegate is not None
            else _UserStreamCredential(credential.api_key, credential.api_secret)
        )
        super().__init__(WebsocketsTestnetUserStreamTransport(), stream_credential, clock=clock)
        self._delegate, self._ready, self._clock = delegate, ready, clock
        self._active_connection = None
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self.observed_at: DomainTime | None = None

    def connect(self):
        # A transport close wakes a blocked receive with an error. The
        # supervisor normally interprets that as a reconnectable gap, but a
        # caller-initiated shutdown must win that race.
        if self._stopping.is_set():
            raise _PrivatePumpStopped("private stream pump is stopping")
        connection = self._delegate.connect() if self._delegate is not None else super().connect()
        with self._lock:
            if self._stopping.is_set():
                stopped = True
            else:
                stopped = False
                self._active_connection = connection
                self.observed_at = self._clock()
        if stopped:
            try:
                connection.close()
            finally:
                raise _PrivatePumpStopped("private stream pump stopped during connect")
        self._ready.set()
        return _CampaignPrivateConnection(connection, self._observe_protocol_reply)

    def _observe_protocol_reply(self) -> None:
        self.observed_at = self._clock()

    def close(self) -> None:
        with self._lock:
            self._stopping.set()
            connection = self._active_connection
        if connection is not None:
            connection.close()


class _PrivatePumpStopped(RuntimeError):
    """Stop a supervisor reconnect when its owning pump is closing."""


class TestnetCampaignPrivatePump:
    """One supervised private subscription with a bounded lossless handoff."""

    def __init__(
        self,
        *,
        credential: _CampaignCredential,
        rest: _CampaignRestApi,
        clock: Callable[[], DomainTime],
        symbols: Sequence[str],
        trade_cursors: Mapping[str, int],
        client_factory: Callable[[_CampaignCredential], _ConnectablePrivateClient] | None = None,
        max_reconnects: int = 3,
    ) -> None:
        self._credential, self._rest, self._clock = credential, rest, clock
        self._symbols = tuple(symbols)
        self._trade_cursors = dict(trade_cursors)
        self._queue: queue.Queue[object] = queue.Queue(maxsize=256)
        self._pending_failure: BaseException | None = None
        self._backlogged = False
        self._sealing = threading.Event()
        self._stop = threading.Event()
        self._acknowledged = threading.Event()
        self._gap = threading.Event()
        self._pending_gap_id: str | None = None
        self._overlap: TestnetPrivateOverlap | None = None
        self.account_marker: TestnetAccountMarker
        self.account_uid: int
        delegate = client_factory(credential) if client_factory is not None else None
        client = _AcknowledgedStreamClient(credential, self._acknowledged, clock, delegate=delegate)
        self._supervisor = TestnetUserDataStreamSupervisor(
            client,
            max_reconnects=max_reconnects,
            on_gap=lambda _at: self._mark_gap("private_stream_interrupted"),
            reconcile_overlap=self._reconcile_overlap,
            clock=clock,
        )
        self._thread = threading.Thread(
            target=self._run, name="gridlab-testnet-campaign-private", daemon=True
        )
        self._stream_client = client
        self._thread.start()

    def _mark_gap(self, reason: str) -> None:
        if self._sealing.is_set():
            raise _PrivatePumpStopped("private producer completing STOP handoff")
        self._gap.set()
        gap_id = uuid.uuid4().hex
        self._pending_gap_id = gap_id
        self._put(TestnetPrivateGap(gap_id, self._clock(), reason))

    def _reconcile_overlap(self, _at: DomainTime | None) -> bool:
        """Authenticate the account and order overlap; keep placement held after any gap."""
        try:
            account = self._rest.account()
            orders = self._rest.open_orders()
            if not isinstance(account.body, Mapping) or not isinstance(orders.body, list):
                return False
            uid = account.body.get("uid", account.body.get("accountId"))
            if uid != self.account_uid:
                return False
            marker = testnet_account_marker_from_rest_snapshot(account.body, ())
            if marker.update_time_ms < self.account_marker.update_time_ms:
                return False
            trades = {
                symbol: self._rest.my_trades(symbol=symbol, from_id=self._trade_cursors[symbol] + 1)
                for symbol in self._symbols
            }
            if any(
                not isinstance(receipt.body, list) or len(receipt.body) >= 1000
                for receipt in trades.values()
            ):
                return False
            self.latest_account = account
            self.account_marker = marker
            self.latest_open_orders = orders
            assert self._pending_gap_id is not None
            self._overlap = TestnetPrivateOverlap(
                self._pending_gap_id, account, orders, trades, marker
            )
            self._put(self._overlap)
            for symbol, receipt in trades.items():
                self._advance_trade_cursor(symbol, receipt.body)
            return True
        except Exception:
            return False

    def _put(self, item: object) -> None:
        while not self._stop.is_set():
            try:
                self._queue.put(item, timeout=0.1)
                return
            except queue.Full:
                continue

    def _run(self) -> None:
        try:
            for frame in self._supervisor.frames():
                self._stream_client.observed_at = frame.received_at
                self._advance_stream_cursor(frame.event)
                self._put(frame)
        except BaseException as error:
            if not self._stop.is_set() and not (
                self._sealing.is_set() and isinstance(error, _PrivatePumpStopped)
            ):
                self._gap.set()
                self._put(error)
        finally:
            self._put(StopIteration())

    def bind_account(
        self,
        account: TestnetRestEvidence,
        orders: TestnetRestEvidence,
        marker: TestnetAccountMarker,
        generation: TestnetGeneration,
    ) -> None:
        uid = (
            account.body.get("uid", account.body.get("accountId"))
            if isinstance(account.body, Mapping)
            else None
        )
        if type(uid) is not int or uid <= 0:
            raise ValueError(
                "authenticated Testnet account snapshot requires a numeric account uid"
            )
        self.account_uid = uid
        self.latest_account, self.latest_open_orders = account, orders
        self.account_marker, self.generation = marker, generation

    def _advance_trade_cursor(self, symbol: str, rows: object) -> None:
        if not isinstance(rows, list):
            raise ValueError("authenticated myTrades evidence must be a complete list")
        for row in rows:
            if not isinstance(row, Mapping) or row.get("symbol", symbol) != symbol:
                raise ValueError("authenticated myTrades evidence contains an invalid symbol row")
            trade_id = row.get("id")
            if type(trade_id) is not int or trade_id < 0:
                raise ValueError("authenticated myTrades evidence requires native trade IDs")
            self._trade_cursors[symbol] = max(self._trade_cursors.get(symbol, -1), trade_id)

    def _advance_stream_cursor(self, event: Mapping[str, Any]) -> None:
        if event.get("e") != "executionReport" or event.get("x") != "TRADE":
            return
        symbol, trade_id = event.get("s"), event.get("t")
        if (
            isinstance(symbol, str)
            and type(trade_id) is int
            and trade_id >= 0
            and symbol in self._trade_cursors
        ):
            self._trade_cursors[symbol] = max(self._trade_cursors[symbol], trade_id)

    @property
    def acknowledged(self) -> bool:
        return self._acknowledged.is_set()

    @property
    def observed_at(self) -> DomainTime | None:
        return self._stream_client.observed_at

    @property
    def gap_open(self) -> bool:
        return self._backlogged or self._gap.is_set() or self._supervisor.gap_open

    def seal_handoff(self) -> None:
        """Stop receiving after orders are terminal, without aborting queued puts."""
        if not self._sealing.is_set():
            self._sealing.set()
            self._stream_client.close()

    @property
    def pending_handoff(self) -> bool:
        """A full turn needs another poll even if the producer is between puts."""
        if self._sealing.is_set() and self._thread.is_alive():
            return True
        return self._backlogged or self._pending_failure is not None or not self._queue.empty()

    def poll(self) -> object | None:
        if self._pending_failure is not None:
            self._backlogged = False
            pending_error = self._pending_failure
            self._pending_failure = None
            raise TestnetUserStreamInterrupted(
                "authenticated Testnet private stream is unavailable"
            ) from pending_error
        try:
            queued_item = self._queue.get_nowait()
        except queue.Empty:
            self._backlogged = False
            return None
        if isinstance(queued_item, StopIteration) and self._sealing.is_set():
            self._backlogged = False
            return None
        if isinstance(queued_item, BaseException):
            self._gap.set()
            if isinstance(queued_item, TestnetUserStreamInterrupted):
                raise queued_item
            raise TestnetUserStreamInterrupted(
                "authenticated Testnet private stream is unavailable"
            ) from queued_item
        return queued_item

    def drain(self) -> tuple[object, ...]:
        result: list[object] = []
        # Bound one owner turn even when the producer continuously refills.
        # Preserve the accepted prefix when failure follows a financial frame.
        for _ in range(self._queue.maxsize):
            try:
                item = self.poll()
            except TestnetUserStreamInterrupted as error:
                if not result:
                    raise
                self._pending_failure = error
                return tuple(result)
            if item is None:
                return tuple(result)
            result.append(item)
        self._backlogged = True
        return tuple(result)

    def acknowledge_overlap(self, gap_id: str) -> None:
        if (
            self._overlap is None
            or gap_id != self._overlap.gap_id
            or gap_id != self._pending_gap_id
        ):
            raise ValueError(
                "private overlap acknowledgment does not match the retained account/trade overlap"
            )
        self._overlap = None
        self._pending_gap_id = None
        self._gap.clear()

    def close(self) -> None:
        self._stop.set()
        self._stream_client.close()
        self._thread.join(timeout=5.0)
        if self._thread.is_alive():
            raise TimeoutError("Testnet private stream did not stop within its bound")


class _CancellationOnlyAdapter:
    def __init__(self, adapter: TestnetDispatchAdapter) -> None:
        self._adapter = adapter

    def dispatch(
        self,
        command: ManagedCommandIntent,
        *,
        attempt_number: int | None = None,
        dispatched_at: DomainTime | None = None,
        follow_on_authorization: TestnetPlanConsequenceAuthorization | None = None,
    ) -> AdapterDispatchResult:
        if command.command_kind.value != "CANCEL_MANAGED_ORDER":
            raise PermissionError("recovery route permits cancellation only")
        if attempt_number is None or dispatched_at is None:
            raise TypeError("cancellation dispatch requires its durable attempt and timestamp")
        return self._adapter.dispatch(
            command,
            attempt_number=attempt_number,
            dispatched_at=dispatched_at,
            follow_on_authorization=follow_on_authorization,
        )


def _validate_preview_rule_evidence(
    preview: TestnetPlanPreview,
    rules: TestnetSymbolVenueRules,
    *,
    cancel_only: bool,
) -> None:
    """Ordinary dispatch pins exact rule evidence; cancellation does not reprice orders."""
    if not cancel_only and preview.venue_rules_id != rules.evidence.evidence_id:
        raise ValueError("authorized plan differs from this grid's current venue rule evidence")


def _validate_campaign_route_authorization(
    authorization: TestnetCampaignAuthorization,
    preview_set: TestnetCampaignPreviewSet,
    *,
    at: DomainTime,
    generation_id: str,
    cancel_only: bool,
) -> None:
    if not cancel_only:
        if not authorization.covers(preview_set, confirmed_at=at):
            raise ValueError("campaign authorization does not cover the current exact preview set")
        return
    # Placement consent expires at its original deadline. The exact persisted
    # account/generation/preview binding still authorizes only existing-order
    # cancellation, whose adapter gate uses covers_cancel without expiry.
    if (
        authorization.campaign_id != preview_set.campaign_id
        or authorization.account_scope_id != preview_set.account_scope_id
        or authorization.account_generation_id != preview_set.account_generation_id
        or authorization.manifest_id != preview_set.manifest_id
        or authorization.preview_set_digest != preview_set.preview_set_digest
        or authorization.confirmed_at.value > at.value
    ):
        raise ValueError("cancellation recovery requires the original exact campaign authorization")
    for entry in preview_set.grids:
        grid_authorization = authorization.grid_authorization(entry.grid_id)
        if (
            grid_authorization.preview_digest != entry.preview.preview_digest
            or not grid_authorization.covers_cancel(generation_id=generation_id)
        ):
            raise ValueError(
                "cancellation recovery is outside the saved grid preview or account generation"
            )


def _settlement_wait(bars, at):
    """Wait for REST propagation only while both admitted candle bounds have headroom."""
    if bars and bars[-1].closed_kline is not None:
        recent = bars[-1]
        receipt_age = at.value - recent.received_time.value
        close_age = at.value - recent.closed_kline.candle_bar.closed_at.value
        margin = timedelta(seconds=7)
        if (
            timedelta(0) <= receipt_age < MAX_KLINE_RECEIPT_AGE - margin
            and timedelta(0) <= close_age < MAX_KLINE_CLOSE_AGE - margin
        ):
            return 5.0
    return 2.5


class TestnetCampaignGridIO:
    """Market continuity and validated strategy inputs for one grid."""

    def __init__(
        self,
        profile: TestnetGridProfile,
        rules: TestnetSymbolVenueRules,
        *,
        rest: _CampaignRestApi,
        clock: Callable[[], DomainTime],
        pump: _MarketRecordPump,
        bootstrap: TestnetKlineBootstrap,
        monotonic: Callable[[], float],
        event_sink: Callable[[TestnetCampaignMarketEvent], bool] | None = None,
    ) -> None:
        self.profile, self.rules = profile, rules
        self._rest, self._clock, self._pump, self._bootstrap = rest, clock, pump, bootstrap
        self._monotonic = monotonic
        self._event_sink = event_sink or (lambda _event: True)
        self.observe_input: Callable[[str, str, object, DomainTime], None] | None = None
        self.generation = ""
        self.problem: str | None = "market_warmup"
        self._pump_terminated = False
        self.bars: tuple[BinancePublicMarketEvent, ...] = ()
        self.last_quote_event: BinancePublicMarketEvent | None = None
        self._pending: Future | None = None
        self._refresh_due = 0.0
        self._last_stream_kline_monotonic: float | None = None
        self._settle_seconds = 2.5
        self._stream_candles: dict[int, BinancePublicMarketEvent] = {}
        self._unresolved_conflict: BinancePublicMarketEvent | None = None
        self._last_conflict_signature: tuple[str, str, str] | None = None
        self.repeated_conflicts = 0
        self._event_sink_failed = False
        self._last_market_feed_diagnostic: dict[str, object] | None = None

    @property
    def market_feed_diagnostic(self) -> Mapping[str, object] | None:
        """Latest bounded source-to-consumer BBO timing sample for status/monitor output.

        This is observational only: it does not change quote admission or freshness
        policy. Queue depth is reported only when a pump exposes the public
        ``queue_depth_frames`` diagnostic.
        """
        if self._last_market_feed_diagnostic is None:
            return None
        return dict(self._last_market_feed_diagnostic)

    def _emit(self, event: TestnetCampaignMarketEvent) -> bool:
        if self._event_sink(event):
            return True
        self._event_sink_failed = True
        self.problem = "market_evidence_backpressure"
        return False

    def poll(self) -> None:
        if self._pump_terminated:
            return
        for _ in range(24):
            try:
                record = self._pump.poll(timeout_seconds=0)
            except TestnetMarketPumpUnavailable as error:
                # The producer has exited. A pending REST result cannot
                # establish a new generation or clear this terminal hold.
                self._pump_terminated = True
                failed_generation = self.generation
                self.generation = ""
                self.last_quote_event = None
                if self._event_sink_failed:
                    # Preserve the first fail-closed cause: if the bounded
                    # evidence queue filled, a later pump terminal marker must
                    # not obscure the lost-event condition.
                    self.problem = "market_evidence_backpressure"
                    return
                cause = error.__cause__
                if isinstance(cause, TestnetMarketReconnectExhausted):
                    self.problem = "public_reconnect_budget_exhausted"
                    self._emit(
                        TestnetCampaignMarketEvent(
                            "connector_incident",
                            self.profile.symbol,
                            self._clock(),
                            failed_generation or None,
                            reason=str(cause),
                            source_record=cause,
                        )
                    )
                    return
                self.problem = f"public_stream:{type(error).__name__}"
                return
            except Exception as error:
                self.problem = f"public_stream:{type(error).__name__}"
                return
            if record is None:
                break
            if self.observe_input is not None:
                self.observe_input(self.profile.symbol, "pump", record, self._clock())
            if isinstance(record, BinanceGenerationStarted):
                self.generation = record.generation.source_identity
                self.problem = "pending_candle_continuity"
                self.last_quote_event = None
                self._refresh_due = 0.0
                self._emit(
                    TestnetCampaignMarketEvent(
                        "generation_started",
                        self.profile.symbol,
                        self._clock(),
                        self.generation,
                        source_record=record,
                    )
                )
            elif isinstance(record, (BinanceGenerationClosed, BinanceConnectorIncident)):
                self._emit(
                    TestnetCampaignMarketEvent(
                        "generation_closed"
                        if isinstance(record, BinanceGenerationClosed)
                        else "connector_incident",
                        self.profile.symbol,
                        self._clock(),
                        self.generation or None,
                        reason=(
                            record.incident.kind
                            if isinstance(record, BinanceConnectorIncident)
                            else "generation_closed"
                        ),
                        details={"fatal": record.fatal}
                        if isinstance(record, BinanceConnectorIncident)
                        else None,
                        source_record=record,
                    )
                )
                if isinstance(record, BinanceGenerationClosed) or record.fatal:
                    self.generation = ""
                    self.last_quote_event = None
                    self.problem = "public_market_continuity_interrupted"
            elif (
                isinstance(record, BinancePublicMarketEvent)
                and record.generation_identity == self.generation
            ):
                if record.book_ticker is not None or record.rest_depth_quote is not None:
                    # Several sources can feed the same grid. Preserve the
                    # newest observed quote when their queued delivery order
                    # differs from source receipt order.
                    previous_quote = self.last_quote_event
                    if (
                        previous_quote is None
                        or record.received_time.value > previous_quote.received_time.value
                        or (
                            record.received_time == previous_quote.received_time
                            and record.generation_identity == previous_quote.generation_identity
                            and record.stream_name == previous_quote.stream_name
                            and record.source_sequence > previous_quote.source_sequence
                        )
                    ):
                        self.last_quote_event = record
                        self._observe_quote_delivery(record)
                if record.closed_kline is not None:
                    self._stream_candles[record.source_sequence] = record
                    if len(self._stream_candles) > 4:
                        del self._stream_candles[min(self._stream_candles)]
                    self._emit(
                        TestnetCampaignMarketEvent(
                            "stream_candle",
                            self.profile.symbol,
                            record.received_time,
                            record.generation_identity,
                            source_record=record,
                        )
                    )
                    self._last_stream_kline_monotonic = self._monotonic()
                    self._settle_seconds = (
                        _settlement_wait(self.bars, self._clock()) if not self.problem else 2.5
                    )
                    self._refresh_due = self._last_stream_kline_monotonic + self._settle_seconds
        now = self._monotonic()
        if self._pending is not None and self._pending.done():
            try:
                generation, request_started, rows = self._pending.result()
                if self.observe_input is not None:
                    observed = self._clock()
                    for row in rows:
                        self.observe_input(self.profile.symbol, "rest_window", row, observed)
                settle_after = (
                    self._last_stream_kline_monotonic + self._settle_seconds
                    if self._last_stream_kline_monotonic is not None
                    else None
                )
                if settle_after is not None and request_started < settle_after:
                    # A request already in flight when the WS close arrived
                    # cannot resolve that candle's disagreement.
                    self.problem = "awaiting_post_close_rest_overlap"
                    self._refresh_due = max(self._refresh_due, settle_after)
                elif generation == self.generation:
                    self._admit_rows(rows)
            except BinancePublicKlineReadUnavailable as error:
                self.problem = "kline_read_unavailable"
                self._emit(
                    TestnetCampaignMarketEvent(
                        "kline_read_refused",
                        self.profile.symbol,
                        self._clock(),
                        self.generation,
                        reason=type(error).__name__,
                    )
                )
            except BinancePublicProtocolError:
                raise
            self._pending = None
        if self.generation and self._pending is None and now >= self._refresh_due:
            generation = self.generation
            # A routine request crossing the minute boundary cannot confirm the
            # next stream close. Only defer if the admitted window has enough
            # remaining lifetime to wait for the settled post-close request.
            self._refresh_due = now + 9.0
            if self.bars and self.problem is None:
                at = self._clock().value
                phase = at.second + at.microsecond / 1_000_000
                delay = (5 - phase) % 60
                age = (at - self.bars[-1].received_time.value).total_seconds()
                close_age = (
                    at - self.bars[-1].closed_kline.candle_bar.closed_at.value
                ).total_seconds()
                if (
                    0 < delay <= 7
                    and 0 <= age
                    and age + delay + 2 < MAX_KLINE_RECEIPT_AGE.total_seconds()
                    and 0 <= close_age
                    and close_age + delay + 2 < MAX_KLINE_CLOSE_AGE.total_seconds()
                ):
                    self._refresh_due = now + delay
                    return
                if 47 < phase <= 54:
                    # Refresh the prior admitted minute before the next closure.
                    self._refresh_due = now + (56 - phase)
            self._pending = _start_testnet_read_task(lambda: self._fetch_rows(generation))

    def _observe_quote_delivery(self, record: BinancePublicMarketEvent) -> None:
        quote = record.best_bid_offer
        if quote is None:
            return
        observed_at = self._clock()
        depth = getattr(self._pump, "queue_depth_frames", None)
        if callable(depth):
            depth = depth()
        if type(depth) is not int or depth < 0:
            depth = None
        self._last_market_feed_diagnostic = {
            "source": record.stream_name,
            "generation_identity": record.generation_identity,
            "source_sequence": record.source_sequence,
            "source_received_at_utc": quote.received_time.value.isoformat(),
            "consumer_observed_at_utc": observed_at.value.isoformat(),
            "source_to_consumer_age_ms": round(
                (observed_at.value - quote.received_time.value).total_seconds() * 1000, 3
            ),
            "pump_queue_depth_frames": depth,
            "handoff_ms": getattr(self._pump, "last_handoff_ms", None),
        }

    def _fetch_rows(
        self,
        generation: str,
    ) -> tuple[str, float, tuple[BinancePublicMarketEvent, ...]]:
        # `clock()` derives from the one accepted server-time calibration. Its
        # millisecond floor is conservative at a candle boundary.
        started = self._monotonic()
        cutoff_ms = int(self._clock().value.timestamp() * 1000)
        rows = self._bootstrap.fetch_initial_window(
            generation_identity=generation,
            received_at=self._clock(),
            venue_server_time_ms=cutoff_ms,
        )
        return generation, started, rows

    def _admit_rows(self, rows: tuple[BinancePublicMarketEvent, ...]) -> None:
        if not rows:
            self.problem = "empty_closed_candle_window"
            return
        retained = self._unresolved_conflict
        rebootstrap = False
        if retained is not None:
            disputed_open = (
                retained.closed_kline.open_time_ms if retained.closed_kline is not None else -1
            )
            in_window = any(
                row.closed_kline and row.closed_kline.open_time_ms == disputed_open for row in rows
            )
            if not in_window:
                if not self._may_rebootstrap(rows):
                    self.problem = "disputed_candle_aged_out_waiting_two_independent_matches"
                    self._emit(
                        TestnetCampaignMarketEvent(
                            "candle_conflict_waiting_rebootstrap",
                            self.profile.symbol,
                            self._clock(),
                            self.generation,
                            cause="disputed_candle_outside_fresh_continuous_window",
                            prior_event=retained,
                        )
                    )
                    return
                pair = self._recent_matching_stream_pair(rows)
                assert pair is not None
                self._emit(
                    TestnetCampaignMarketEvent(
                        "kline_rebootstrap",
                        self.profile.symbol,
                        self._clock(),
                        self.generation,
                        cause="aged_disputed_candle_superseded_by_two_independent_exact_ws_overlaps",
                        prior_event=retained,
                        source_record=pair,
                    )
                )
                rebootstrap = True
            else:
                try:
                    reconcile_testnet_kline_overlap(
                        previous_closed_klines=(retained,),
                        replacement_closed_klines=rows,
                    )
                except TestnetKlineOverlapConflict as conflict:
                    replacement = self._row_for_open_time(rows, disputed_open)
                    self._retain_conflict(
                        conflict.prior_event or retained,
                        replacement,
                        cause="retained_disputed_candle_rest_overlap_conflict",
                        details=conflict.details,
                    )
                    return
                except ValueError:
                    self.problem = "disputed_candle_overlap_unavailable"
                    return
            self._unresolved_conflict = None
            self._last_conflict_signature = None
        if self.bars and not rebootstrap:
            prior = self.bars[-1]
            prior_open = prior.closed_kline.open_time_ms if prior.closed_kline is not None else -1
            if self._row_for_open_time(rows, prior_open) is None:
                self.problem = "rest_window_overlap_unavailable"
                return
            if not self._check_exact_overlap(prior, rows, cause="prior_rest_window_conflict"):
                return
        for event in self._stream_candles.values():
            candle = event.closed_kline
            if candle is None or self._row_for_open_time(rows, candle.open_time_ms) is None:
                continue
            if not self._check_exact_overlap(
                event, rows, cause="independent_stream_rest_overlap_conflict"
            ):
                return
        self.bars = rows
        self.problem = "market_evidence_backpressure" if self._event_sink_failed else None
        self._emit(
            TestnetCampaignMarketEvent(
                "kline_window_admitted",
                self.profile.symbol,
                rows[-1].received_time,
                self.generation,
                source_record=rows[-1],
                details={"candle_count": len(rows)},
            )
        )

    def _check_exact_overlap(
        self,
        prior: BinancePublicMarketEvent,
        rows: tuple[BinancePublicMarketEvent, ...],
        *,
        cause: str,
    ) -> bool:
        prior_candle = prior.closed_kline
        if prior_candle is None:
            self.problem = "invalid_prior_kline_evidence"
            return False
        try:
            reconcile_testnet_kline_overlap(
                previous_closed_klines=(prior,), replacement_closed_klines=rows
            )
            return True
        except TestnetKlineOverlapConflict as conflict:
            replacement = self._row_for_open_time(rows, prior_candle.open_time_ms)
            self._retain_conflict(
                conflict.prior_event or prior,
                replacement,
                cause=cause,
                details=conflict.details,
            )
            return False
        except ValueError:
            self.problem = "kline_overlap_unavailable"
            return False

    @staticmethod
    def _row_for_open_time(rows: tuple[BinancePublicMarketEvent, ...], open_time_ms: int):
        return next(
            (
                row
                for row in rows
                if row.closed_kline and row.closed_kline.open_time_ms == open_time_ms
            ),
            None,
        )

    def _retain_conflict(
        self,
        prior: BinancePublicMarketEvent,
        replacement: BinancePublicMarketEvent | None,
        *,
        cause: str,
        details: Mapping[str, object],
    ) -> None:
        if self._unresolved_conflict is None:
            # One early independent read for a newly disputed close. A
            # persistent mismatch stays blocked on the normal cadence.
            self._refresh_due = min(self._refresh_due, self._monotonic() + 0.4)
        self._unresolved_conflict = prior
        self.problem = "conflicting_closed_candle"
        # REST overlap can return the same disputed candle on every refresh.
        # Keep the safety refusal latched but avoid writing the same conflict
        # repeatedly; emit again only when the replacement source content
        # changes, so each distinct disagreement remains auditable.
        prior_hash = prior.source_payload_sha256 or ""
        replacement_hash = replacement.source_payload_sha256 if replacement is not None else ""
        signature = (self.generation, prior_hash, replacement_hash or repr(sorted(details.items())))
        if signature == self._last_conflict_signature:
            self.repeated_conflicts += 1
            return
        self._last_conflict_signature = signature
        self._emit(
            TestnetCampaignMarketEvent(
                "candle_conflict",
                self.profile.symbol,
                self._clock(),
                self.generation,
                cause=cause,
                prior_event=prior,
                replacement_event=replacement,
                details=dict(details),
            )
        )

    def _recent_matching_stream_pair(
        self,
        rows: tuple[BinancePublicMarketEvent, ...],
    ) -> tuple[BinancePublicMarketEvent, BinancePublicMarketEvent] | None:
        first_candle = rows[0].closed_kline if rows else None
        last_candle = rows[-1].closed_kline if rows else None
        first_open = first_candle.open_time_ms if first_candle is not None else None
        last_open = last_candle.open_time_ms if last_candle is not None else None
        matching = []
        for event in self._stream_candles.values():
            candle = event.closed_kline
            if (
                candle is None
                or event.generation_identity != self.generation
                or not event.stream_name.endswith("@kline_1m")
                or first_open is None
                or last_open is None
                or not first_open <= candle.open_time_ms <= last_open
            ):
                continue
            try:
                reconcile_testnet_kline_overlap(
                    previous_closed_klines=(event,), replacement_closed_klines=rows
                )
            except (ValueError, TestnetKlineOverlapConflict):
                continue
            matching.append(event)
        matching.sort(
            key=lambda event: event.closed_kline.open_time_ms if event.closed_kline else -1
        )
        for left, right in zip(matching, matching[1:]):
            left_candle, right_candle = left.closed_kline, right.closed_kline
            if (
                left_candle is not None
                and right_candle is not None
                and right_candle.open_time_ms - left_candle.open_time_ms == 60_000
                and right.source_sequence - left.source_sequence == 60_000
            ):
                return left, right
        return None

    def _may_rebootstrap(self, rows: tuple[BinancePublicMarketEvent, ...]) -> bool:
        if not rows or rows[-1].closed_kline is None:
            return False
        at = self._clock()
        receipt_age = (at.value - rows[-1].received_time.value).total_seconds()
        close_age = (at.value - rows[-1].closed_kline.candle_bar.closed_at.value).total_seconds()
        return (
            0 <= receipt_age <= MAX_KLINE_RECEIPT_AGE.total_seconds()
            and 0 <= close_age <= MAX_KLINE_CLOSE_AGE.total_seconds()
            and self._recent_matching_stream_pair(rows) is not None
        )

    def proposal_inputs(self, at: DomainTime) -> TestnetCampaignProposalInputs:
        quote = self._validated_bbo(at)
        bars = tuple(
            row.closed_kline.candle_bar for row in self.bars if row.closed_kline is not None
        )
        if not self.generation or not bars:
            return TestnetCampaignProposalInputs(
                None,
                self.rules,
                None,
                self.problem or "market_warmup",
            )
        window = TestnetClosedCandleWindow(
            self.profile.symbol, self.generation, "1m", bars, self.bars[-1].received_time
        )
        reason = self.problem
        if reason is None and quote is None:
            reason = "quote_unavailable_or_stale"
        if (
            reason is None
            and not 0
            <= (at.value - window.received_at.value).total_seconds()
            <= MAX_KLINE_RECEIPT_AGE.total_seconds()
        ):
            reason = "closed_candle_receipt_stale"
        if (
            reason is None
            and not 0
            <= (at.value - bars[-1].closed_at.value).total_seconds()
            <= MAX_KLINE_CLOSE_AGE.total_seconds()
        ):
            reason = "closed_candle_stale"
        return TestnetCampaignProposalInputs(
            window, self.rules, quote if reason is None else None, reason
        )

    def _validated_bbo(self, at: DomainTime) -> BestBidOffer | None:
        event = self.last_quote_event
        if event is None:
            return None
        # Binance bookTicker has no exchange event timestamp. Its typed
        # ``best_bid_offer`` property uses the exact receipt time for both
        # event and receipt time; requiring exchange_event_time_ms here would
        # reject every valid live bookTicker frame.
        bbo = event.best_bid_offer
        if bbo is None or bbo.symbol != self.profile.symbol:
            return None
        # REST depth evidence ages from request start, including transit time.
        if bbo.received_time.value > at.value:
            return None
        age = at.value - bbo.event_time.value
        if age < timedelta(0) or age > MAX_QUOTE_AGE:
            return None
        return bbo


class TestnetCampaignIO:
    """One authenticated account/private stream plus isolated per-grid feeds."""

    def __init__(
        self,
        *,
        profiles: Sequence[TestnetGridProfile],
        credential: BinanceTestnetCredential,
        rest_api_factory: Callable[[object], _CampaignRestApi] | None = None,
        transport_factory: Callable[[], TestnetRestTransport] | None = None,
        market_pump_factory: Callable[
            [TestnetApplicationConfig, _CampaignRestApi, Callable[[], DomainTime]],
            _MarketRecordPump,
        ]
        | None = None,
        private_stream_factory: Callable[[_CampaignCredential], _ConnectablePrivateClient]
        | None = None,
        private_max_reconnects: int = 3,
        monotonic: Callable[[], float] = time.monotonic,
        local_clock: Callable[[], DomainTime] = _utc_now,
    ) -> None:
        _validate_profiles(profiles)
        self._monotonic = monotonic
        self._credential = credential
        self._transport = (transport_factory or CampaignReadTransport)()
        rest, clock_discipline, self.clock = _create_testnet_rest_api(
            credential,
            local_clock=local_clock,
            monotonic=monotonic,
            rest_api_factory=rest_api_factory,
            transport_factory=lambda: self._transport,
        )
        self.clock_discipline: ClockCalibration | None = clock_discipline
        if not isinstance(rest, _CampaignRestApi):
            raise TypeError("Testnet REST client does not implement the campaign read contract")
        self.rest: _CampaignRestApi = rest
        self.clock_evidence = None
        self.observe_safety = None
        self._clock_observations = []
        self.last_clock_samples = ()
        self.clock_problem: str | None = None
        self._clock_future: Future | None = None
        self._next_clock_check = monotonic() + _CLOCK_CHECK_SECONDS
        if self.clock_discipline is not None:
            sent_at = self.clock()
            time_receipt = self.rest.server_time()
            self._clock_observations.append((sent_at, time_receipt))
            self.clock_evidence = _observed_testnet_clock_evidence(
                discovery=SimpleNamespace(server_time_response=time_receipt),
                request_started_at=sent_at,
                clock_discipline=self.clock_discipline,
            )
        self.account_evidence = self.rest.account()
        self.open_orders_evidence = self.rest.open_orders()
        if not isinstance(self.account_evidence.body, Mapping) or not isinstance(
            self.open_orders_evidence.body, list
        ):
            raise ValueError(
                "campaign startup requires complete authenticated account and openOrders evidence"
            )
        uid = self.account_evidence.body.get("uid", self.account_evidence.body.get("accountId"))
        if type(uid) is not int or uid <= 0:
            raise ValueError(
                "authenticated Testnet account snapshot requires a numeric account uid"
            )
        self.account_uid = uid
        self.account_marker = testnet_account_marker_from_rest_snapshot(
            self.account_evidence.body, ()
        )
        self.generation = TestnetGenerationLedger(credential).establish(
            self.account_marker, at=self.account_evidence.received_at
        )
        self.grids: dict[str, TestnetCampaignGridIO] = {}
        self._market_events: queue.Queue[TestnetCampaignMarketEvent] = queue.Queue(maxsize=256)
        self._market_event_overflow = False
        self.exchange_info_evidence: dict[str, TestnetRestEvidence] = {}
        self.my_trades_evidence: dict[str, TestnetRestEvidence] = {}
        self._trade_cursors = {profile.symbol: -1 for profile in profiles}
        grid_settings: list[
            tuple[
                TestnetGridProfile,
                TestnetSymbolVenueRules,
                TestnetApplicationConfig,
                TestnetKlineBootstrap,
            ]
        ] = []
        for profile in profiles:
            exchange = self.rest.exchange_info(symbol=profile.symbol)
            self.exchange_info_evidence[profile.symbol] = exchange
            body = exchange.body
            if not isinstance(body, Mapping):
                raise TestnetDiscoveryError("exchangeInfo did not contain a symbol document")
            rules = venue_rules_from_exchange_info(
                body,
                symbol=profile.symbol,
                source=testnet_exchange_info_source(profile.symbol),
                observed_at=exchange.received_at,
            )
            if (
                rules.environment != "testnet"
                or rules.symbol_status != "TRADING"
                or not rules.spot_trading_allowed
                or not rules.limit_maker_supported
            ):
                raise TestnetDiscoveryError(
                    "campaign symbol rules do not permit Testnet Spot LIMIT_MAKER"
                )
            symbol_rules = TestnetSymbolVenueRules(profile.symbol, rules)
            trades = self.rest.my_trades(symbol=profile.symbol, limit=1000)
            if not isinstance(trades.body, list):
                raise ValueError("campaign startup requires complete per-symbol myTrades evidence")
            self.my_trades_evidence[profile.symbol] = trades
            for row in trades.body:
                if not isinstance(row, Mapping) or type(row.get("id")) is not int or row["id"] < 0:
                    raise ValueError("campaign startup myTrades evidence requires native trade IDs")
                self._trade_cursors[profile.symbol] = max(
                    self._trade_cursors[profile.symbol], row["id"]
                )
            config = TestnetApplicationConfig(symbol=profile.symbol, base_asset=profile.symbol[:-4])
            bootstrap = TestnetKlineBootstrap(config=config, receipt_clock=self.clock)
            grid_settings.append((profile, symbol_rules, config, bootstrap))

        # Complete bounded REST startup reads before starting worker threads.
        # The private subscription is then acknowledged before market workers;
        # campaign preview performs its own opening account/trade overlap.
        self.private = TestnetCampaignPrivatePump(
            credential=credential,
            rest=self.rest,
            clock=self.clock,
            symbols=tuple(profile.symbol for profile in profiles),
            trade_cursors=self._trade_cursors,
            client_factory=private_stream_factory,
            max_reconnects=private_max_reconnects,
        )
        self.private.bind_account(
            self.account_evidence, self.open_orders_evidence, self.account_marker, self.generation
        )
        started_pumps = []
        try:
            for profile, symbol_rules, config, bootstrap in grid_settings:
                pump = (
                    market_pump_factory(config, self.rest, self.clock)
                    if market_pump_factory is not None
                    else _TestnetMarketRecordPump(
                        config, wall_clock=self.clock, rest_api=self.rest, max_reconnects=32
                    )
                )
                if not isinstance(pump, _MarketRecordPump):
                    raise TypeError(
                        "Testnet market pump does not implement the campaign record contract"
                    )
                started_pumps.append(pump)
                self.grids[profile.grid_id] = TestnetCampaignGridIO(
                    profile,
                    symbol_rules,
                    rest=self.rest,
                    clock=self.clock,
                    pump=pump,
                    bootstrap=bootstrap,
                    monotonic=monotonic,
                    event_sink=self._record_market_event,
                )
        except BaseException:
            for pump in reversed(started_pumps):
                close = getattr(pump, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass
            try:
                self.private.close()
            except Exception:
                pass
            raise

    @property
    def clock_ready(self) -> bool:
        discipline = self.clock_discipline
        if discipline is None or self.clock_problem is not None or self.clock_evidence is None:
            return False
        try:
            discipline.require_placement_ready()
        except TestnetClockUnavailable:
            return False
        return True

    @property
    def private_ready(self) -> bool:
        observed = self.private.observed_at
        return (
            self.private.acknowledged
            and not self.private.gap_open
            and observed is not None
            and timedelta(0) <= self.clock().value - observed.value <= _MAX_PRIVATE_LIVENESS_AGE
        )

    @property
    def private_observed_at(self) -> DomainTime | None:
        return self.private.observed_at

    def bind_capture(self, capture) -> None:
        self.observe_safety = capture.record_safety
        self._drain_clock_observations()
        for symbol, receipt in self.exchange_info_evidence.items():
            self.observe_safety(receipt, symbol=symbol)
        for grid in self.grids.values():
            grid.observe_input = capture.record_input

    def _drain_clock_observations(self):
        if self.observe_safety is not None:
            self.last_clock_samples = tuple(self._clock_observations)
            for sent, receipt in self._clock_observations:
                self.observe_safety(receipt, sent_at=sent)
        self._clock_observations.clear()

    def poll(self) -> None:
        now = self._monotonic()
        if self._clock_future is not None and self._clock_future.done():
            try:
                self.clock_evidence = self._clock_future.result()
                self.clock_problem = None
            except Exception as error:
                self.clock_evidence = None
                self.clock_problem = f"clock_refresh:{type(error).__name__}"
            self._clock_future = None
            self._drain_clock_observations()
        if (
            self.clock_discipline is not None
            and self._clock_future is None
            and (
                now >= self._next_clock_check
                or (
                    now >= self._next_clock_check - _CLOCK_CHECK_SECONDS + _MIN_CLOCK_CHECK_SECONDS
                    and (
                        self.clock_discipline.refresh_due
                        or self.clock_discipline.validation_retry_due
                    )
                )
            )
        ):
            self._next_clock_check = now + _CLOCK_CHECK_SECONDS
            discipline = self.clock_discipline
            self._clock_future = _start_testnet_read_task(
                lambda: _read_testnet_clock_evidence(
                    discipline, self.rest, self.clock, observations=self._clock_observations
                )
            )
        for grid in self.grids.values():
            grid.poll()
        if self._market_event_overflow:
            raise RuntimeError("campaign market evidence queue overflowed before durable drain")

    def _record_market_event(self, event: TestnetCampaignMarketEvent) -> bool:
        try:
            self._market_events.put_nowait(event)
            return True
        except queue.Full:
            self._market_event_overflow = True
            return False

    def drain_market_events(self, *, maximum: int = 128) -> tuple[TestnetCampaignMarketEvent, ...]:
        if type(maximum) is not int or not 1 <= maximum <= 256:
            raise ValueError("market evidence drain size must be from 1 through 256")
        result = []
        for _ in range(maximum):
            try:
                result.append(self._market_events.get_nowait())
            except queue.Empty:
                break
        return tuple(result)

    def drain_private(self) -> tuple[object, ...]:
        return self.private.drain()

    def acknowledge_private_overlap(self, gap_id: str) -> None:
        self.private.acknowledge_overlap(gap_id)

    def make_routes(
        self,
        preview_set: TestnetCampaignPreviewSet,
        authorization: TestnetCampaignAuthorization,
        *,
        generation: TestnetGeneration | None = None,
        cancel_only: bool = False,
        preview_rules: Mapping[str, TestnetSymbolVenueRules] | None = None,
    ) -> tuple[TestnetGridDispatchRoute, ...]:
        """Build symbol routes from each exact preview and its scoped authorization."""
        from gridlab.runtime.testnet_campaign_dispatch import TestnetGridDispatchRoute
        from gridlab.runtime.testnet import BinanceTestnetAdapter

        now = self.clock()
        if not self.clock_ready or (not cancel_only and not self.private_ready):
            raise ValueError(
                "Testnet routes require a healthy calibrated clock and, for placement, acknowledged private stream"
            )
        _validate_campaign_route_authorization(
            authorization,
            preview_set,
            at=now,
            generation_id=(generation or self.generation).generation_id,
            cancel_only=cancel_only,
        )
        route_generation = generation or self.generation
        if route_generation != self.generation and (
            not cancel_only
            or route_generation.credential_fingerprint != self.generation.credential_fingerprint
            or route_generation.key_vault_version != self.generation.key_vault_version
        ):
            raise ValueError(
                "historical generation routes are permitted only for same-credential cancellation recovery"
            )
        if route_generation.closure_reason is not None:
            raise ValueError("closed Testnet generations cannot receive campaign routes")
        entries = {entry.grid_id: entry for entry in preview_set.grids}
        if set(entries) != set(self.grids):
            raise ValueError("authorized preview set must cover every campaign grid exactly once")
        routes: list[TestnetGridDispatchRoute] = []
        if preview_rules is not None and (cancel_only or set(preview_rules) != set(self.grids)):
            raise ValueError("rotated rules require complete placement coverage")
        for grid_id, grid in self.grids.items():
            entry = entries[grid_id]
            preview = entry.preview
            rules = grid.rules if preview_rules is None else preview_rules[grid_id]
            _validate_preview_rule_evidence(preview, rules, cancel_only=cancel_only)
            if (
                entry.symbol != grid.profile.symbol
                or entry.effective_profile_id != grid.profile.effective_profile_id
                or entry.run_id != preview.run_id
                or entry.allocation_id != preview.allocation_id
                or preview.symbol != grid.profile.symbol
                or preview.generation_id != route_generation.generation_id
                or preview.previewed_at.value > now.value
                or (not cancel_only and preview.expires_at.value <= now.value)
            ):
                raise ValueError(
                    "authorized plan differs from this grid's current venue or market identity"
                )
            grid_authorization = authorization.grid_authorization(grid_id)
            if (
                grid_authorization.preview_digest != preview.preview_digest
                or (
                    not grid_authorization.covers_cancel(
                        generation_id=route_generation.generation_id
                    )
                    if cancel_only
                    else not grid_authorization.covers(
                        epoch_id=preview.epoch_id,
                        generation_id=preview.generation_id,
                        at=now,
                    )
                )
                or grid_authorization.run_id != preview.run_id
                or grid_authorization.allocation_id != preview.allocation_id
                or grid_authorization.configuration_id != preview.configuration_id
                or grid_authorization.risk_limits_identity != preview.risk_limits_identity
            ):
                raise ValueError(
                    "grid authorization does not cover its exact current Testnet preview"
                )
            if not preview.configuration_id or not preview.risk_limits_identity:
                raise ValueError(
                    "Testnet route requires exact preview configuration and risk identities"
                )
            adapter: TestnetDispatchAdapter = BinanceTestnetAdapter(
                transport=self._transport,
                credential=self._credential,
                symbol=grid.profile.symbol,
                rules=rules.evidence,
                generation=route_generation,
                authorization=grid_authorization,
                clock=self.clock_discipline,
            )
            if cancel_only:
                adapter = _CancellationOnlyAdapter(adapter)
            routes.append(
                TestnetGridDispatchRoute(
                    grid_id=entry.grid_id,
                    symbol=entry.symbol,
                    run_id=entry.run_id,
                    allocation_id=entry.allocation_id,
                    effective_profile_id=entry.effective_profile_id,
                    venue_rules=rules.evidence,
                    generation=route_generation,
                    configuration_id=preview.configuration_id or "",
                    risk_limits_identity=preview.risk_limits_identity or "",
                    adapter=adapter,
                )
            )
        return tuple(routes)

    def close(self) -> None:
        failures = []
        try:
            self.private.close()
        except Exception as error:
            failures.append(error)
        for grid in self.grids.values():
            close = getattr(grid._pump, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as error:
                    failures.append(error)
        if isinstance(self._transport, CampaignReadTransport):
            self._transport.close()
        if failures:
            raise RuntimeError(
                "Testnet campaign I/O shutdown did not complete cleanly"
            ) from failures[0]


def _validate_profiles(profiles: Sequence[TestnetGridProfile]) -> None:
    if not isinstance(profiles, Sequence) or not 1 <= len(profiles) <= 5:
        raise ValueError("Testnet campaign requires one through five grid profiles")
    if any(type(profile) is not TestnetGridProfile for profile in profiles):
        raise TypeError("Testnet campaign profiles must be validated TestnetGridProfile values")
    if len({profile.grid_id for profile in profiles}) != len(profiles):
        raise ValueError("Testnet campaign grid IDs must be unique")
    if len({profile.symbol for profile in profiles}) != len(profiles):
        raise ValueError("Testnet campaign symbols must be unique")
    if len({profile.allocation_id for profile in profiles}) != len(profiles):
        raise ValueError("Testnet campaign allocation IDs must be unique")


def compose_testnet_campaign_io(**kwargs: Any) -> TestnetCampaignIO:
    return TestnetCampaignIO(**kwargs)


__all__ = [
    "TestnetCampaignGridIO",
    "TestnetCampaignIO",
    "TestnetCampaignMarketEvent",
    "TestnetCampaignPrivatePump",
    "TestnetCampaignProposalInputs",
    "compose_testnet_campaign_io",
]
