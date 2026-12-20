"""Independent Spot Testnet REST quote evidence for a public depth generation."""

from concurrent.futures import Future
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
import re
from typing import Callable

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
from gridlab.runtime.binance_public import (
    BinanceConnectorIncident,
    BinanceDepthSnapshotRecord,
    BinanceGenerationClosed,
    BinanceGenerationStarted,
    BinanceHttpResponse,
    BinancePublicProtocolError,
    BinancePublicMarketEvent,
    parse_binance_depth_snapshot,
)
from gridlab.runtime.market_data import BestBidOffer, DepthDecision, MarketEventKind
from gridlab.runtime.testnet_private_api import TestnetApiError
from gridlab.runtime.testnet_transport import TestnetTransportError

TESTNET_REST_DEPTH_BBO_SCHEMA = "binance-testnet-rest-depth-bbo/v1"
TESTNET_REST_DEPTH_BBO_STREAM = "depth-rest-bbo"
TESTNET_DEPTH_BBO_MAX_ROUND_TRIP = timedelta(seconds=2)
_REFRESH_AFTER = timedelta(seconds=1.2)
_FAILED_READ_INTERVAL_SECONDS = 3.0
_MIN_GLOBAL_READ_INTERVAL_SECONDS = 1.0


def testnet_rest_depth_quote(
    *,
    symbol: str,
    generation_identity: str,
    request_started_at: DomainTime,
    response_received_at: DomainTime,
    source_payload: str,
) -> BinancePublicMarketEvent:
    if not re.fullmatch(r"[A-Z0-9]{1,20}", symbol) or not generation_identity:
        raise ValueError("Testnet REST depth quote requires symbol and generation provenance")
    if (
        not timedelta(0)
        <= response_received_at.value - request_started_at.value
        < TESTNET_DEPTH_BBO_MAX_ROUND_TRIP
    ):
        raise ValueError("Testnet REST depth quote has an invalid or expired request window")
    snapshot = parse_binance_depth_snapshot(
        BinanceHttpResponse(200, {}, source_payload.encode("utf-8")),
        symbol=symbol,
        limit=5,
        max_response_bytes=16 * 1024,
        received_time=response_received_at,
    )
    sides = []
    for levels in (snapshot.bids, snapshot.asks):
        indexed = {Decimal(price): (price, quantity) for price, quantity in levels}
        if (
            not indexed
            or len(indexed) != len(levels)
            or any(Decimal(quantity) <= 0 for _, quantity in levels)
        ):
            raise ValueError(
                "Testnet REST depth quote requires distinct positive levels on both sides"
            )
        sides.append(indexed)
    bids, asks = sides
    best_bid, best_ask = max(bids), min(asks)
    if best_bid >= best_ask:
        raise ValueError("Testnet REST depth quote is crossed or locked")
    bid, bid_qty = bids[best_bid]
    ask, ask_qty = asks[best_ask]
    provenance = {
        "symbol": symbol,
        "generation_identity": generation_identity,
        "method": "GET",
        "endpoint": "/api/v3/depth",
        "limit": 5,
        "last_update_id": snapshot.last_update_id,
        "request_started_at": request_started_at.identity_payload(),
        "response_received_at": response_received_at.identity_payload(),
        "source_payload_sha256": snapshot.source_payload_sha256,
    }
    key = content_identity(TESTNET_REST_DEPTH_BBO_SCHEMA, provenance)
    quote = BestBidOffer(
        schema_version="market-bbo/v1",
        source_event_key=key,
        source_sequence=snapshot.last_update_id,
        symbol=symbol,
        # There is no exchange timestamp. Start bounds the age conservatively.
        event_time=request_started_at,
        received_time=response_received_at,
        bid_price=bid,
        bid_quantity=bid_qty,
        ask_price=ask,
        ask_quantity=ask_qty,
    )
    event = CanonicalEvent.create(
        schema=TESTNET_REST_DEPTH_BBO_SCHEMA,
        source=EventSource("binance-testnet-public", TESTNET_REST_DEPTH_BBO_STREAM),
        source_event_key=key,
        source_sequence=snapshot.last_update_id,
        event_time=quote.event_time,
        received_time=quote.received_time,
        correlation_id=generation_identity,
        causation_id=snapshot.source_payload_sha256,
        payload={
            **provenance,
            "source_payload": snapshot.source_payload,
            "bid_price": bid,
            "bid_quantity": bid_qty,
            "ask_price": ask,
            "ask_quantity": ask_qty,
        },
    )
    return BinancePublicMarketEvent(
        schema_version="binance-public-market-event/v1",
        kind=MarketEventKind.BBO,
        symbol=symbol,
        stream_name=TESTNET_REST_DEPTH_BBO_STREAM,
        source_event_key=key,
        source_sequence_scope=TESTNET_REST_DEPTH_BBO_STREAM,
        source_sequence=snapshot.last_update_id,
        exchange_event_time_ms=None,
        exchange_trade_time_ms=None,
        received_time=response_received_at,
        generation_identity=generation_identity,
        source_payload=snapshot.source_payload,
        source_payload_sha256=snapshot.source_payload_sha256,
        content_fingerprint=key,
        canonical_event=event,
        trade=None,
        book_ticker=None,
        depth_diff=None,
        depth_update_range=None,
        rest_depth_quote=quote,
    )


@dataclass(frozen=True, slots=True)
class _PendingQuote:
    symbol: str
    generation: str
    previous: BinancePublicMarketEvent | None
    response: Future
    early_retry: bool
    started: float


class TestnetBBORefresh:
    """Select quotes on the market consumer. Only the bounded HTTP read runs off-thread."""

    __test__ = False

    def __init__(
        self,
        *,
        fetch: Callable,
        required_symbols: frozenset[str],
        wall_clock: Callable[[], DomainTime],
        monotonic: Callable[[], float],
        submit: Callable[[Callable], Future],
        observe: Callable[[dict], None] | None = None,
    ) -> None:
        self._fetch = fetch
        self._symbols = required_symbols
        self._clock = wall_clock
        self._monotonic = monotonic
        self._submit = submit
        self._observe = observe
        self._generation: str | None = None
        self._depth_sequence: dict[str, int] = {}
        self._quotes: dict[str, BinancePublicMarketEvent] = {}
        self._pending: _PendingQuote | None = None
        self._next_request_by_symbol: dict[str, float] = {}
        self._early_retry_symbols: set[str] = set()
        self._next_request_at = 0.0
        self._throttled_until = 0.0

    def observe_market(self, record: object) -> bool:
        """Return whether the record can be delivered to normal market ingestion."""
        if isinstance(record, BinanceGenerationStarted):
            self._reset(record.generation.source_identity)
        elif isinstance(record, BinanceGenerationClosed):
            if record.generation.source_identity == self._generation:
                self._reset(None)
        elif isinstance(record, BinanceConnectorIncident) and record.fatal:
            if record.generation_identity == self._generation:
                self._reset(None)
        elif isinstance(record, BinanceDepthSnapshotRecord):
            snapshot = record.snapshot
            if (
                record.generation_identity == self._generation
                and record.bridge_status is DepthDecision.ACCEPT
                and snapshot.symbol in self._symbols
            ):
                # Quiet books may have an accepted bootstrap snapshot but no
                # streamed diff. Use its sequence as the floor for fresh REST.
                self._depth_sequence[snapshot.symbol] = max(
                    snapshot.last_update_id,
                    self._depth_sequence.get(snapshot.symbol, 0),
                )
        elif isinstance(record, BinancePublicMarketEvent):
            if record.generation_identity != self._generation:
                return False
            if record.kind is MarketEventKind.DEPTH_DIFF:
                self._depth_sequence[record.symbol] = max(
                    record.source_sequence,
                    self._depth_sequence.get(record.symbol, 0),
                )
            elif record.kind is MarketEventKind.BBO:
                return self._select(record)
        return True

    def _reset(self, generation: str | None) -> None:
        self._generation = generation
        self._depth_sequence.clear()
        self._quotes.clear()
        self._early_retry_symbols.clear()
        # A request from the old generation still owns the single read slot.

    def _select(self, record: BinancePublicMarketEvent) -> bool:
        quote = record.best_bid_offer
        if quote is None or record.symbol not in self._symbols:
            return False
        previous = self._quotes.get(record.symbol)
        if previous is not None:
            if previous.source_sequence == record.source_sequence:
                prior_quote = previous.best_bid_offer
                assert prior_quote is not None
                if _quote_values(quote) != _quote_values(prior_quote):
                    self._record_outcome("conflicting_quote")
                    self._reset(None)
                    raise ValueError(
                        "Testnet public sources conflict for the same order-book update"
                    )
            if (
                previous.source_sequence > record.source_sequence
                or previous.received_time.value > record.received_time.value
                or previous.best_bid_offer.event_time.value > quote.event_time.value
            ):
                return False
        self._quotes[record.symbol] = record
        return True

    def poll(self) -> BinancePublicMarketEvent | None:
        pending = self._pending
        if pending is not None:
            if not pending.response.done():
                return None
            self._pending = None
            try:
                quote = pending.response.result()
            except TestnetApiError as error:
                self._apply_throttle(error.status_code, error.retry_after_seconds)
                self._record_outcome(f"http_{error.status_code}")
            except TestnetTransportError as error:
                response = getattr(error, "last_response", None)
                if response is not None:
                    self._apply_throttle(response.status_code, response.retry_after_seconds)
                self._record_outcome("transport_failure")
            except (BinancePublicProtocolError, ValueError):
                self._record_outcome("invalid_response")
            else:
                refusal = self._response_refusal(pending, quote)
                if refusal is None:
                    self._next_request_by_symbol.pop(pending.symbol, None)
                    self._record_outcome("accepted")
                    if pending.early_retry and self._observe is not None:
                        self._observe({"event": "rest_bbo_early_retry", "outcome": "accepted"})
                    return quote
                self._record_outcome("superseded_or_expired", detail=refusal)
                if refusal in {
                    "older_than_observed_depth",
                    "newer_quote_selected",
                    "older_than_selected_mark",
                }:
                    # A successful response behind a moving book is not a
                    # transport failure. Keep the global and venue cooldowns.
                    self._next_request_by_symbol[pending.symbol] = (
                        pending.started + _REFRESH_AFTER.total_seconds()
                    )
                if (
                    refusal == "older_than_observed_depth"
                    and pending.previous is not None
                    and not pending.early_retry
                ):
                    # Preserve the global cooldown and venue backoff. A
                    # successful newer update still has to pass selection.
                    self._early_retry_symbols.add(pending.symbol)
                    self._next_request_by_symbol[pending.symbol] = self._next_request_at
        self._schedule()
        return None

    def _apply_throttle(self, status_code: int, retry_after: int | None) -> None:
        if status_code in {418, 429}:
            if retry_after is None:
                retry_after = 120 if status_code == 418 else 60
            self._throttled_until = self._monotonic() + retry_after

    def _response_refusal(
        self, pending: _PendingQuote, record: BinancePublicMarketEvent
    ) -> str | None:
        quote = record.best_bid_offer
        assert quote is not None
        now = self._clock().value
        if self._generation != pending.generation:
            return "generation_changed"
        if self._quotes.get(pending.symbol) is not pending.previous:
            return "newer_quote_selected"
        if record.source_sequence < self._depth_sequence.get(pending.symbol, 0):
            return "older_than_observed_depth"
        if (
            not quote.event_time.value <= record.received_time.value <= now
            or now - record.received_time.value > TESTNET_DEPTH_BBO_MAX_ROUND_TRIP
            or now - quote.event_time.value >= 2 * TESTNET_DEPTH_BBO_MAX_ROUND_TRIP
        ):
            return "response_window_expired"
        return None if self._select(record) else "older_than_selected_mark"

    def _schedule(self) -> None:
        generation = self._generation
        started = self._monotonic()
        if (
            generation is None
            or not self._depth_sequence
            or started < max(self._throttled_until, self._next_request_at)
        ):
            return
        now = self._clock().value

        def due(symbol: str) -> float:
            current = self._quotes.get(symbol)
            return (
                current.best_bid_offer.event_time.value.timestamp()
                if current is not None
                else float("-inf")
            )

        for symbol in sorted(self._symbols, key=lambda symbol: (due(symbol), symbol)):
            previous = self._quotes.get(symbol)
            if started < self._next_request_by_symbol.get(symbol, 0.0):
                continue
            if (
                previous is not None
                and now - previous.best_bid_offer.event_time.value < _REFRESH_AFTER
            ):
                continue
            self._next_request_at = started + _MIN_GLOBAL_READ_INTERVAL_SECONDS
            self._next_request_by_symbol[symbol] = started + _FAILED_READ_INTERVAL_SECONDS
            deadline = started + TESTNET_DEPTH_BBO_MAX_ROUND_TRIP.total_seconds()
            future = self._submit(lambda: self._read(symbol, generation, deadline))
            early_retry = symbol in self._early_retry_symbols
            self._early_retry_symbols.discard(symbol)
            if early_retry and self._observe is not None:
                self._observe({"event": "rest_bbo_early_retry", "outcome": "attempted"})
            self._pending = _PendingQuote(
                symbol, generation, previous, future, early_retry, started
            )
            return

    def _read(self, symbol: str, generation: str, deadline: float) -> BinancePublicMarketEvent:
        request_started_at = self._clock()
        response = self._fetch(symbol=symbol, read_deadline=lambda: deadline)
        if (
            response.method != "GET"
            or response.path != "/api/v3/depth"
            or response.status_code != 200
            or self._monotonic() >= deadline
        ):
            raise ValueError("Testnet REST depth quote response is outside its request bound")
        return testnet_rest_depth_quote(
            symbol=symbol,
            generation_identity=generation,
            request_started_at=request_started_at,
            response_received_at=response.received_at,
            source_payload=response.raw_payload,
        )

    def _record_outcome(self, outcome: str, *, detail: str = "") -> None:
        if self._observe is not None:
            self._observe({"event": "rest_bbo_result", "outcome": outcome, "detail": detail})


def _quote_values(quote: BestBidOffer) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    return (
        Decimal(quote.bid_price),
        Decimal(quote.bid_quantity),
        Decimal(quote.ask_price),
        Decimal(quote.ask_quantity),
    )
