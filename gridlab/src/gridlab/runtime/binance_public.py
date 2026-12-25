from __future__ import annotations

import hashlib
import http.client
import json
from collections import OrderedDict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from functools import cached_property, lru_cache
import math
import queue
import re
import socket
import threading
import time
from typing import Any, Callable, Generator, Iterable, Iterator, Mapping, Protocol, TypeVar
import urllib.error
import urllib.request
import uuid
from urllib.parse import urlencode, urlsplit

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import CanonicalEvent, DomainTime, EventSource
from gridlab.runtime.market_data import (
    BestBidOffer,
    CaptureQuality,
    DepthDecision,
    DepthDerivedBBOObservation,
    DepthDiff,
    MarketAggregateTrade,
    MarketDataGeneration,
    MarketEventKind,
    MarketIncident,
    MarketKline,
    MarketTrade,
)


BINANCE_PUBLIC_WS_ENDPOINT = "wss://data-stream.binance.vision"
BINANCE_PUBLIC_REST_ENDPOINT = "https://data-api.binance.vision"
BINANCE_AGGREGATE_TRADES_REST_ENDPOINT = f"{BINANCE_PUBLIC_REST_ENDPOINT}/api/v3/aggTrades"
BINANCE_TESTNET_PUBLIC_WS_ENDPOINT = "wss://stream.testnet.binance.vision"
BINANCE_TESTNET_PUBLIC_REST_API_BASE_URL = "https://testnet.binance.vision/api"
BINANCE_TESTNET_AGGREGATE_TRADES_REST_ENDPOINT = (
    f"{BINANCE_TESTNET_PUBLIC_REST_API_BASE_URL}/v3/aggTrades"
)
BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE = 1000
# Leave a WebSocket service point before a full 48-observation Paper batch accrues.
_AGGREGATE_RECONCILIATION_EMIT_SLICE_SIZE = 24
BINANCE_AGGREGATE_TRADES_REQUEST_WEIGHT = 4
BINANCE_DEPTH_SNAPSHOT_REQUEST_WEIGHT = 50
BINANCE_REST_WEIGHT_WINDOW_SECONDS = 60.0
BINANCE_DEPTH_MAX_SNAPSHOT_LEVELS = 1000
# The tracked book includes post-snapshot price levels learned from sequence-valid diffs.
BINANCE_DEPTH_MAX_TRACKED_LEVELS = 4096
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class BinancePublicMarketDataEnvironment(str, Enum):
    """Fixed public market-data endpoint sets; arbitrary hosts are not configurable."""

    PRODUCTION_PUBLIC = "production_public"
    TESTNET = "testnet"


def _rest_api_base_url(environment: BinancePublicMarketDataEnvironment) -> str:
    if environment is BinancePublicMarketDataEnvironment.TESTNET:
        return BINANCE_TESTNET_PUBLIC_REST_API_BASE_URL
    return f"{BINANCE_PUBLIC_REST_ENDPOINT}/api"


class BinancePublicProtocolError(ValueError):
    pass


class BinanceSourceTimeError(BinancePublicProtocolError):
    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(detail)
        self.kind = kind


class _JsonNumber(str):
    pass


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise BinancePublicProtocolError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise BinancePublicProtocolError(f"invalid JSON number {value!r}")


def _decode_json_value(raw_message: str | bytes) -> tuple[str, bytes, Any]:
    try:
        if isinstance(raw_message, bytes):
            payload_bytes = raw_message
            text = raw_message.decode("utf-8", errors="strict")
        elif isinstance(raw_message, str):
            text = raw_message
            payload_bytes = raw_message.encode("utf-8", errors="strict")
        else:
            raise TypeError("WebSocket message must be text or UTF-8 bytes")
        decoded = json.loads(
            text,
            object_pairs_hook=_unique_json_object,
            parse_float=_JsonNumber,
            parse_constant=_reject_json_constant,
        )
    except BinancePublicProtocolError:
        raise
    except (
        UnicodeDecodeError,
        UnicodeEncodeError,
        TypeError,
        ValueError,
        RecursionError,
    ) as exc:
        raise BinancePublicProtocolError("malformed Binance public JSON frame") from exc
    return text, payload_bytes, decoded


def _decode_json(raw_message: str | bytes) -> tuple[str, bytes, dict[str, Any]]:
    text, payload_bytes, decoded = _decode_json_value(raw_message)
    if not isinstance(decoded, dict):
        raise BinancePublicProtocolError("combined stream frame must be a JSON object")
    return text, payload_bytes, decoded


def _json_array_item_payloads(source_payload: str) -> tuple[str, ...]:
    decoder = json.JSONDecoder(
        object_pairs_hook=_unique_json_object,
        parse_float=_JsonNumber,
        parse_constant=_reject_json_constant,
    )
    index = 0

    def skip_whitespace() -> None:
        nonlocal index
        while index < len(source_payload) and source_payload[index] in " \t\r\n":
            index += 1

    skip_whitespace()
    if index >= len(source_payload) or source_payload[index] != "[":
        raise BinancePublicProtocolError("public aggregate-trade response must be a JSON array")
    index += 1
    result: list[str] = []
    while True:
        skip_whitespace()
        if index < len(source_payload) and source_payload[index] == "]":
            index += 1
            break
        start = index
        try:
            _, index = decoder.raw_decode(source_payload, index)
        except BinancePublicProtocolError:
            raise
        except (ValueError, RecursionError) as exc:
            raise BinancePublicProtocolError(
                "malformed public aggregate-trade response array"
            ) from exc
        result.append(source_payload[start:index])
        skip_whitespace()
        if index < len(source_payload) and source_payload[index] == ",":
            index += 1
            continue
        if index < len(source_payload) and source_payload[index] == "]":
            index += 1
            break
        raise BinancePublicProtocolError("malformed public aggregate-trade response array")
    skip_whitespace()
    if index != len(source_payload):
        raise BinancePublicProtocolError("trailing data in public aggregate-trade response")
    return tuple(result)


def _required_int(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    if type(value) is not int or value <= 0:
        raise BinancePublicProtocolError(f"{key} must be a positive JSON integer")
    return value


def _required_nonnegative_int(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    if type(value) is not int or value < 0:
        raise BinancePublicProtocolError(f"{key} must be a non-negative JSON integer")
    return value


def _required_string(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if type(value) is not str or not value:
        raise BinancePublicProtocolError(f"{key} must be a non-empty JSON string")
    return value


def _decimal_string(value: Any, *, name: str, allow_zero: bool) -> str:
    if type(value) is not str or not value:
        raise BinancePublicProtocolError(f"{name} must remain a source decimal string")
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise BinancePublicProtocolError(f"{name} is not a valid decimal string") from exc
    if not number.is_finite() or number < 0 or (not allow_zero and number == 0):
        raise BinancePublicProtocolError(f"{name} is outside its valid decimal range")
    return value


def _domain_time_from_millis(value: int | None, *, name: str) -> DomainTime:
    if type(value) is not int or value <= 0:
        raise BinancePublicProtocolError(f"{name} must be a positive millisecond timestamp")
    try:
        return DomainTime(_EPOCH + timedelta(milliseconds=value))
    except OverflowError as exc:
        raise BinancePublicProtocolError(f"{name} is outside the supported time range") from exc


def _canonical_fingerprint(data: dict[str, object] | list[object]) -> str:
    def encode(value: object) -> str:
        if isinstance(value, _JsonNumber):
            return f"number:{value}"
        if isinstance(value, dict):
            fields = (
                f"{json.dumps(key, ensure_ascii=False)}:{encode(item)}"
                for key, item in sorted(value.items())
            )
            return "{" + ",".join(fields) + "}"
        if isinstance(value, list):
            return "[" + ",".join(encode(item) for item in value) + "]"
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    canonical = encode(data)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class BinanceBookTicker:
    schema_version: str
    source_event_key: str
    source_sequence_scope: str
    source_sequence: int
    symbol: str
    update_id: int
    received_time: DomainTime
    bid_price: str
    bid_quantity: str
    ask_price: str
    ask_quantity: str

    def __post_init__(self) -> None:
        if self.schema_version != "binance-book-ticker/v1":
            raise ValueError("invalid Binance book ticker schema")
        if not re.fullmatch(r"[a-z0-9]{1,20}@bookTicker", self.source_sequence_scope):
            raise ValueError("book ticker sequence scope must name its source stream")
        if (
            self.source_sequence <= 0
            or self.update_id != self.source_sequence
            or self.source_event_key != f"{self.source_sequence_scope}:update:{self.update_id}"
        ):
            raise ValueError("book ticker identity fields must agree")


@dataclass(frozen=True, slots=True)
class BinancePublicMarketEvent:
    schema_version: str
    kind: MarketEventKind
    symbol: str
    stream_name: str
    source_event_key: str
    source_sequence_scope: str
    source_sequence: int
    exchange_event_time_ms: int | None
    exchange_trade_time_ms: int | None
    received_time: DomainTime
    generation_identity: str
    source_payload: str
    source_payload_sha256: str
    content_fingerprint: str
    canonical_event: CanonicalEvent | None
    trade: MarketTrade | None
    book_ticker: BinanceBookTicker | None
    depth_diff: DepthDiff | None
    depth_update_range: tuple[int, int] | None
    aggregate_trade: MarketAggregateTrade | None = None
    closed_kline: MarketKline | None = None
    rest_depth_quote: BestBidOffer | None = None

    def __post_init__(self) -> None:
        if self.schema_version != "binance-public-market-event/v1":
            raise ValueError("invalid Binance public event schema")
        if self.source_sequence_scope != self.stream_name:
            raise ValueError("source sequence scope must match the source stream")
        if not self.generation_identity or not self.source_payload:
            raise ValueError("generation identity and exact source payload are required")
        representations = sum(
            value is not None
            for value in (
                self.trade,
                self.book_ticker,
                self.depth_diff,
                self.aggregate_trade,
                self.closed_kline,
                self.rest_depth_quote,
            )
        )
        if representations != 1:
            raise ValueError("each source event must have exactly one normalized representation")
        if self.aggregate_trade is not None and (
            self.kind is not MarketEventKind.AGGREGATE_TRADE
            or self.aggregate_trade.symbol != self.symbol
            or self.aggregate_trade.source_event_key != self.source_event_key
            or self.aggregate_trade.aggregate_id != self.source_sequence
        ):
            raise ValueError("aggregate trade identity fields must agree")
        if self.closed_kline is not None and (
            self.kind is not MarketEventKind.KLINE
            or self.closed_kline.symbol != self.symbol
            or self.closed_kline.source_event_key != self.source_event_key
            or self.closed_kline.source_sequence != self.source_sequence
            or self.closed_kline.interval != "1m"
        ):
            raise ValueError("closed kline identity fields must agree")
        if self.kind is MarketEventKind.KLINE and self.closed_kline is None:
            raise ValueError("Kline events require a fully closed adaptation bar")
        if self.kind is MarketEventKind.BBO:
            if self.exchange_event_time_ms is not None or (
                self.book_ticker is not None and self.canonical_event is not None
            ):
                raise ValueError("direct Binance BBO has no exchange event time")
        if self.rest_depth_quote is not None and (
            self.kind is not MarketEventKind.BBO
            or self.canonical_event is None
            or self.rest_depth_quote.source_event_key != self.source_event_key
            or self.rest_depth_quote.source_sequence != self.source_sequence
            or self.rest_depth_quote.symbol != self.symbol
            or self.rest_depth_quote.received_time != self.received_time
        ):
            raise ValueError("REST depth quote requires its exact BBO and canonical provenance")

    @property
    def best_bid_offer(self) -> BestBidOffer | None:
        ticker = self.book_ticker
        if ticker is None:
            return self.rest_depth_quote
        return BestBidOffer(
            schema_version="market-bbo/v1",
            source_event_key=ticker.source_event_key,
            source_sequence=ticker.source_sequence,
            symbol=ticker.symbol,
            # bookTicker has no exchange timestamp.
            event_time=self.received_time,
            received_time=self.received_time,
            bid_price=ticker.bid_price,
            bid_quantity=ticker.bid_quantity,
            ask_price=ticker.ask_price,
            ask_quantity=ticker.ask_quantity,
        )


def _validate_exchange_timestamps(
    data: dict[str, Any],
    *,
    stream_name: str,
    received_time: DomainTime,
    config: BinancePublicMarketDataConfig,
) -> None:
    max_event_age_seconds = config.max_exchange_event_age_seconds
    max_future_skew_seconds = config.max_exchange_future_skew_seconds
    timestamp_fields: tuple[str, ...]
    if stream_name.endswith("@trade") or stream_name.endswith("@aggTrade"):
        timestamp_fields = ("E", "T")
    elif stream_name.endswith("@kline_1m"):
        timestamp_fields = ("E",)
    elif stream_name.endswith("@depth@100ms"):
        timestamp_fields = ("E",)
        policy = config.aggregate_trade_reconciliation_policy
        if policy is not None:
            max_event_age_seconds = policy.max_depth_event_age_seconds
            max_future_skew_seconds = policy.max_exchange_future_skew_seconds
    else:
        return

    for timestamp_field in timestamp_fields:
        source_time = _domain_time_from_millis(
            _required_int(data, timestamp_field),
            name=timestamp_field,
        )
        age_seconds = (received_time.value - source_time.value).total_seconds()
        if age_seconds > max_event_age_seconds:
            raise BinanceSourceTimeError(
                "STALE_EXCHANGE_TIME",
                f"{timestamp_field} exchange timestamp is stale by {age_seconds:.3f}s",
            )
        if age_seconds < -max_future_skew_seconds:
            raise BinanceSourceTimeError(
                "FUTURE_EXCHANGE_TIME",
                f"{timestamp_field} exchange timestamp is {-age_seconds:.3f}s ahead of receive time",
            )


def _validate_aggregate_trade_timestamps(
    data: dict[str, Any],
    *,
    received_time: DomainTime,
    policy: BinanceAggregateTradeReconciliationPolicy,
) -> None:
    event_time = _domain_time_from_millis(_required_int(data, "E"), name="E")
    trade_time = _domain_time_from_millis(_required_int(data, "T"), name="T")
    event_age_seconds = (received_time.value - event_time.value).total_seconds()
    trade_age_seconds = (received_time.value - trade_time.value).total_seconds()
    for field_name, age_seconds in (("E", event_age_seconds), ("T", trade_age_seconds)):
        if age_seconds < -policy.max_exchange_future_skew_seconds:
            raise BinanceSourceTimeError(
                "FUTURE_EXCHANGE_TIME",
                f"{field_name} exchange timestamp is {-age_seconds:.3f}s ahead of receive time",
            )
    if trade_age_seconds > policy.max_aggregate_event_age_seconds:
        raise BinanceSourceTimeError(
            "STALE_EXCHANGE_TIME",
            f"T exchange timestamp is stale by {trade_age_seconds:.3f}s",
        )


def _websocket_handshake_throttle(exc: BaseException) -> tuple[int, str | None] | None:
    response = getattr(exc, "response", None)
    status_code = getattr(response, "status_code", None)
    if type(status_code) is not int:
        status_code = getattr(exc, "status_code", None)
    if type(status_code) is not int or status_code not in {418, 429}:
        return None

    headers = getattr(response, "headers", None)
    if headers is None:
        headers = getattr(exc, "headers", None)
    retry_after: str | None = None
    if headers is not None:
        try:
            value = headers.get("Retry-After")
        except AttributeError:
            value = None
        if value is None:
            try:
                value = next(
                    item for key, item in headers.items() if str(key).lower() == "retry-after"
                )
            except (AttributeError, StopIteration):
                value = None
        if value is not None:
            retry_after = str(value)
    if retry_after is None:
        retry_after = getattr(exc, "retry_after", None)
        if retry_after is not None:
            retry_after = str(retry_after)
    return status_code, retry_after


def normalize_binance_public_message(
    raw_message: str | bytes,
    *,
    config: BinancePublicMarketDataConfig,
    received_time: DomainTime,
    generation_identity: str,
) -> BinancePublicMarketEvent | None:
    source_payload, source_bytes, wrapper = _decode_json(raw_message)
    stream_name = wrapper.get("stream")
    data = wrapper.get("data")
    if type(stream_name) is not str or not isinstance(data, dict):
        raise BinancePublicProtocolError("combined stream frame must contain stream and data")
    if stream_name not in config.stream_names:
        raise BinancePublicProtocolError("frame is outside the configured public subscriptions")
    data_symbol = data.get("s")
    if stream_name.endswith("@bookTicker"):
        subscribed_symbol = stream_name.split("@", 1)[0].upper()
        allowed_bbo_symbols = {config.symbol, *config.additional_bbo_symbols}
        if subscribed_symbol not in allowed_bbo_symbols or data_symbol != subscribed_symbol:
            raise BinancePublicProtocolError(
                "book-ticker frame symbol does not match a configured Spot subscription"
            )
    elif data_symbol != config.symbol:
        raise BinancePublicProtocolError("frame symbol does not match the configured Spot symbol")
    if stream_name.endswith("@aggTrade"):
        policy = config.aggregate_trade_reconciliation_policy
        if policy is None:
            raise BinancePublicProtocolError(
                "aggregate trade stream requires an explicit reconciliation policy"
            )
        _validate_aggregate_trade_timestamps(
            data,
            received_time=received_time,
            policy=policy,
        )
    else:
        _validate_exchange_timestamps(
            data,
            stream_name=stream_name,
            received_time=received_time,
            config=config,
        )
    payload_hash = hashlib.sha256(source_bytes).hexdigest()
    fingerprint = _canonical_fingerprint(data)

    if stream_name.endswith("@kline_1m"):
        if data.get("e") != "kline":
            raise BinancePublicProtocolError("kline stream carried an unexpected event type")
        kline = data.get("k")
        if not isinstance(kline, dict):
            raise BinancePublicProtocolError("k must be a JSON object")
        if kline.get("s") != config.symbol:
            raise BinancePublicProtocolError(
                "kline symbol does not match the configured Spot symbol"
            )
        if kline.get("i") != "1m":
            raise BinancePublicProtocolError("only Binance Spot 1m klines are supported")
        is_closed = kline.get("x")
        if type(is_closed) is not bool:
            raise BinancePublicProtocolError("k.x must be a JSON boolean")
        open_time_ms = _required_int(kline, "t")
        close_time_ms = _required_int(kline, "T")
        if open_time_ms % 60_000 != 0 or close_time_ms != open_time_ms + 59_999:
            raise BinancePublicProtocolError("1m kline open and close timestamps are inconsistent")
        if not is_closed:
            # Updates to the active candle are transport facts only. They are
            # deliberately withheld from the adaptation-evidence type path.
            return None

        try:
            closed_kline = MarketKline(
                schema_version="market-kline/v1",
                source_event_key=(f"binance-spot:{config.symbol}:kline:1m:{open_time_ms}"),
                source_sequence=open_time_ms,
                symbol=config.symbol,
                interval="1m",
                open_time_ms=open_time_ms,
                close_time_ms=close_time_ms,
                event_time=_domain_time_from_millis(_required_int(data, "E"), name="E"),
                received_time=received_time,
                open=_decimal_string(kline.get("o"), name="k.o", allow_zero=False),
                high=_decimal_string(kline.get("h"), name="k.h", allow_zero=False),
                low=_decimal_string(kline.get("l"), name="k.l", allow_zero=False),
                close=_decimal_string(kline.get("c"), name="k.c", allow_zero=False),
                volume=_decimal_string(kline.get("v"), name="k.v", allow_zero=True),
            )
        except ValueError as exc:
            raise BinancePublicProtocolError(str(exc)) from exc

        event_time_ms = _required_int(data, "E")
        source_event_key = closed_kline.source_event_key
        canonical_event = CanonicalEvent.create(
            schema="market-kline/v1",
            source=EventSource(system=config.generation_source_name, stream=stream_name),
            source_event_key=source_event_key,
            source_sequence=open_time_ms,
            event_time=closed_kline.event_time,
            received_time=received_time,
            correlation_id=generation_identity,
            causation_id=None,
            payload={
                "interval": "1m",
                "open_time_ms": open_time_ms,
                "close_time_ms": close_time_ms,
                "event_time_ms": event_time_ms,
                "open": closed_kline.open,
                "high": closed_kline.high,
                "low": closed_kline.low,
                "close": closed_kline.close,
                "volume": closed_kline.volume,
                "source_payload": source_payload,
                "source_payload_sha256": payload_hash,
            },
        )
        return BinancePublicMarketEvent(
            schema_version="binance-public-market-event/v1",
            kind=MarketEventKind.KLINE,
            symbol=config.symbol,
            stream_name=stream_name,
            source_event_key=source_event_key,
            source_sequence_scope=stream_name,
            source_sequence=open_time_ms,
            exchange_event_time_ms=event_time_ms,
            exchange_trade_time_ms=None,
            received_time=received_time,
            generation_identity=generation_identity,
            source_payload=source_payload,
            source_payload_sha256=payload_hash,
            content_fingerprint=fingerprint,
            canonical_event=canonical_event,
            trade=None,
            book_ticker=None,
            depth_diff=None,
            depth_update_range=None,
            closed_kline=closed_kline,
        )

    if stream_name.endswith("@aggTrade"):
        if data.get("e") != "aggTrade":
            raise BinancePublicProtocolError(
                "aggregate trade stream carried an unexpected event type"
            )
        aggregate_id = _required_nonnegative_int(data, "a")
        first_trade_id = _required_nonnegative_int(data, "f")
        last_trade_id = _required_nonnegative_int(data, "l")
        if first_trade_id > last_trade_id:
            raise BinancePublicProtocolError("aggregate trade ID range is inverted")
        event_time_ms = _required_int(data, "E")
        trade_time_ms = _required_int(data, "T")
        price = _decimal_string(data.get("p"), name="p", allow_zero=False)
        quantity = _decimal_string(data.get("q"), name="q", allow_zero=False)
        buyer_is_maker = data.get("m")
        if type(buyer_is_maker) is not bool:
            raise BinancePublicProtocolError("m must be a JSON boolean")
        is_best_match = data.get("M")
        if type(is_best_match) is not bool:
            raise BinancePublicProtocolError("M must be a JSON boolean")
        source_event_key = f"binance-spot:{config.symbol}:aggregate:{aggregate_id}"
        source = EventSource(system=config.generation_source_name, stream=stream_name)
        trade_time = _domain_time_from_millis(trade_time_ms, name="T")
        canonical_event = CanonicalEvent.create(
            schema="market-aggregate-trade/v1",
            source=source,
            source_event_key=source_event_key,
            source_sequence=aggregate_id,
            event_time=trade_time,
            received_time=received_time,
            correlation_id=generation_identity,
            causation_id=None,
            payload={
                "aggregate_id": aggregate_id,
                "first_trade_id": first_trade_id,
                "last_trade_id": last_trade_id,
                "event_time_ms": event_time_ms,
                "trade_time_ms": trade_time_ms,
                "price": price,
                "quantity": quantity,
                "buyer_is_maker": buyer_is_maker,
                "is_best_match": is_best_match,
                "source_payload": source_payload,
                "source_payload_sha256": payload_hash,
            },
        )
        aggregate_trade = MarketAggregateTrade(
            schema_version="market-aggregate-trade/v1",
            source_event_key=source_event_key,
            source_sequence=aggregate_id,
            symbol=config.symbol,
            aggregate_id=aggregate_id,
            first_trade_id=first_trade_id,
            last_trade_id=last_trade_id,
            trade_time=trade_time,
            received_time=received_time,
            price=price,
            quantity=quantity,
            buyer_is_maker=buyer_is_maker,
            is_best_match=is_best_match,
        )
        return BinancePublicMarketEvent(
            schema_version="binance-public-market-event/v1",
            kind=MarketEventKind.AGGREGATE_TRADE,
            symbol=config.symbol,
            stream_name=stream_name,
            source_event_key=source_event_key,
            source_sequence_scope=stream_name,
            source_sequence=aggregate_id,
            exchange_event_time_ms=event_time_ms,
            exchange_trade_time_ms=trade_time_ms,
            received_time=received_time,
            generation_identity=generation_identity,
            source_payload=source_payload,
            source_payload_sha256=payload_hash,
            content_fingerprint=fingerprint,
            canonical_event=canonical_event,
            trade=None,
            book_ticker=None,
            depth_diff=None,
            depth_update_range=None,
            aggregate_trade=aggregate_trade,
        )

    if stream_name.endswith("@trade"):
        if data.get("e") != "trade":
            raise BinancePublicProtocolError("trade stream carried an unexpected event type")
        trade_id = _required_int(data, "t")
        event_time_ms = _required_int(data, "E")
        trade_time_ms = _required_int(data, "T")
        price = _decimal_string(data.get("p"), name="p", allow_zero=False)
        quantity = _decimal_string(data.get("q"), name="q", allow_zero=False)
        buyer_is_maker = data.get("m")
        if type(buyer_is_maker) is not bool:
            raise BinancePublicProtocolError("m must be a JSON boolean")
        source_event_key = f"{stream_name}:trade:{trade_id}"
        side = "SELL" if buyer_is_maker else "BUY"
        source = EventSource(system=config.generation_source_name, stream=stream_name)
        canonical_event = CanonicalEvent.create(
            schema="market-trade/v1",
            source=source,
            source_event_key=source_event_key,
            source_sequence=trade_id,
            event_time=_domain_time_from_millis(trade_time_ms, name="T"),
            received_time=received_time,
            correlation_id=generation_identity,
            causation_id=None,
            payload={
                "trade_id": trade_id,
                "event_time_ms": event_time_ms,
                "trade_time_ms": trade_time_ms,
                "price": price,
                "quantity": quantity,
                "is_buyer_maker": buyer_is_maker,
                "side": side,
                "source_payload": source_payload,
                "source_payload_sha256": payload_hash,
            },
        )
        trade = MarketTrade(
            schema_version="market-trade/v1",
            source_event_key=source_event_key,
            source_sequence=trade_id,
            symbol=config.symbol,
            trade_time=_domain_time_from_millis(trade_time_ms, name="T"),
            received_time=received_time,
            price=price,
            quantity=quantity,
            side=side,
        )
        return BinancePublicMarketEvent(
            schema_version="binance-public-market-event/v1",
            kind=MarketEventKind.TRADE,
            symbol=config.symbol,
            stream_name=stream_name,
            source_event_key=source_event_key,
            source_sequence_scope=stream_name,
            source_sequence=trade_id,
            exchange_event_time_ms=event_time_ms,
            exchange_trade_time_ms=trade_time_ms,
            received_time=received_time,
            generation_identity=generation_identity,
            source_payload=source_payload,
            source_payload_sha256=payload_hash,
            content_fingerprint=fingerprint,
            canonical_event=canonical_event,
            trade=trade,
            book_ticker=None,
            depth_diff=None,
            depth_update_range=None,
        )

    if stream_name.endswith("@bookTicker"):
        update_id = _required_int(data, "u")
        bid_price = _decimal_string(data.get("b"), name="b", allow_zero=False)
        bid_quantity = _decimal_string(data.get("B"), name="B", allow_zero=True)
        ask_price = _decimal_string(data.get("a"), name="a", allow_zero=False)
        ask_quantity = _decimal_string(data.get("A"), name="A", allow_zero=True)
        source_event_key = f"{stream_name}:update:{update_id}"
        ticker = BinanceBookTicker(
            schema_version="binance-book-ticker/v1",
            source_event_key=source_event_key,
            source_sequence_scope=stream_name,
            source_sequence=update_id,
            symbol=subscribed_symbol,
            update_id=update_id,
            received_time=received_time,
            bid_price=bid_price,
            bid_quantity=bid_quantity,
            ask_price=ask_price,
            ask_quantity=ask_quantity,
        )
        return BinancePublicMarketEvent(
            schema_version="binance-public-market-event/v1",
            kind=MarketEventKind.BBO,
            symbol=subscribed_symbol,
            stream_name=stream_name,
            source_event_key=source_event_key,
            source_sequence_scope=stream_name,
            source_sequence=update_id,
            exchange_event_time_ms=None,
            exchange_trade_time_ms=None,
            received_time=received_time,
            generation_identity=generation_identity,
            source_payload=source_payload,
            source_payload_sha256=payload_hash,
            content_fingerprint=fingerprint,
            canonical_event=None,
            trade=None,
            book_ticker=ticker,
            depth_diff=None,
            depth_update_range=None,
        )

    if data.get("e") != "depthUpdate":
        raise BinancePublicProtocolError("depth stream carried an unexpected event type")
    first_update_id = _required_int(data, "U")
    final_update_id = _required_int(data, "u")
    if first_update_id > final_update_id:
        raise BinancePublicProtocolError("depth update range is inverted")
    event_time_ms = _required_int(data, "E")
    bids = _depth_levels(data.get("b"), name="b")
    asks = _depth_levels(data.get("a"), name="a")
    source_event_key = f"{stream_name}:update:{final_update_id}"
    source = EventSource(system=config.generation_source_name, stream=stream_name)
    canonical_event = CanonicalEvent.create(
        schema="market-depth-diff/v1",
        source=source,
        source_event_key=source_event_key,
        source_sequence=final_update_id,
        event_time=_domain_time_from_millis(event_time_ms, name="E"),
        received_time=received_time,
        correlation_id=generation_identity,
        causation_id=None,
        payload={
            "first_update_id": first_update_id,
            "final_update_id": final_update_id,
            "event_time_ms": event_time_ms,
            "bids": bids,
            "asks": asks,
            "source_payload": source_payload,
            "source_payload_sha256": payload_hash,
        },
    )
    depth_diff = DepthDiff(
        schema_version="market-depth-diff/v1",
        source_event_key=source_event_key,
        source_sequence=final_update_id,
        symbol=config.symbol,
        event_time=_domain_time_from_millis(event_time_ms, name="E"),
        received_time=received_time,
        update_id=final_update_id,
        bids=bids,
        asks=asks,
    )
    return BinancePublicMarketEvent(
        schema_version="binance-public-market-event/v1",
        kind=MarketEventKind.DEPTH_DIFF,
        symbol=config.symbol,
        stream_name=stream_name,
        source_event_key=source_event_key,
        source_sequence_scope=stream_name,
        source_sequence=final_update_id,
        exchange_event_time_ms=event_time_ms,
        exchange_trade_time_ms=None,
        received_time=received_time,
        generation_identity=generation_identity,
        source_payload=source_payload,
        source_payload_sha256=payload_hash,
        content_fingerprint=fingerprint,
        canonical_event=canonical_event,
        trade=None,
        book_ticker=None,
        depth_diff=depth_diff,
        depth_update_range=(first_update_id, final_update_id),
    )


def parse_binance_public_klines_rest_page(
    response: BinanceHttpResponse,
    *,
    config: BinancePublicMarketDataConfig,
    received_time: DomainTime,
    venue_server_time_ms: int,
    generation_identity: str,
) -> tuple[BinancePublicMarketEvent, ...]:
    """Normalize exact REST Kline rows into closed, source-tagged market events."""
    if not isinstance(response, BinanceHttpResponse):
        raise TypeError("Kline parser requires a typed Binance HTTP response")
    if config.kline_1m_enabled is not True:
        raise BinancePublicProtocolError("1m Kline parsing requires the configured Kline stream")
    if not isinstance(received_time, DomainTime):
        raise TypeError("Kline response requires a local received time")
    if type(venue_server_time_ms) is not int or venue_server_time_ms <= 0:
        raise ValueError("Kline response requires positive Testnet server time")
    if not isinstance(generation_identity, str) or not generation_identity:
        raise ValueError("Kline response requires its bound market-data generation identity")
    if response.status_code != 200:
        raise BinancePublicProtocolError(
            f"Binance Kline REST endpoint returned HTTP {response.status_code}"
        )
    if not response.body:
        raise BinancePublicProtocolError("Binance Kline REST response was empty")
    if len(response.body) > config.max_kline_response_bytes:
        raise BinancePublicProtocolError("Binance Kline REST response exceeded its byte limit")
    try:
        payload = response.body.decode("utf-8", errors="strict")
        row_payloads = _json_array_item_payloads(payload)
    except (UnicodeDecodeError, BinancePublicProtocolError) as exc:
        raise BinancePublicProtocolError("malformed Binance Kline REST response") from exc

    stream_name = "rest:/api/v3/klines"
    events: list[BinancePublicMarketEvent] = []
    previous_open_time_ms: int | None = None
    for row_payload in row_payloads:
        try:
            row = json.loads(
                row_payload,
                parse_float=_JsonNumber,
                parse_constant=_reject_json_constant,
            )
        except (TypeError, ValueError, RecursionError) as exc:
            raise BinancePublicProtocolError("malformed Binance Kline REST row") from exc
        if not isinstance(row, list) or len(row) != 12:
            raise BinancePublicProtocolError("Binance Kline REST rows must contain 12 fields")
        open_time_ms = row[0]
        close_time_ms = row[6]
        if (
            type(open_time_ms) is not int
            or open_time_ms <= 0
            or open_time_ms % 60_000 != 0
            or type(close_time_ms) is not int
            or close_time_ms != open_time_ms + 59_999
        ):
            raise BinancePublicProtocolError("Binance 1m Kline timestamps are inconsistent")
        if previous_open_time_ms is not None and open_time_ms <= previous_open_time_ms:
            raise BinancePublicProtocolError("Binance Kline rows are duplicated or out of order")
        previous_open_time_ms = open_time_ms
        open_price = _decimal_string(row[1], name="open", allow_zero=False)
        high_price = _decimal_string(row[2], name="high", allow_zero=False)
        low_price = _decimal_string(row[3], name="low", allow_zero=False)
        close_price = _decimal_string(row[4], name="close", allow_zero=False)
        volume = _decimal_string(row[5], name="volume", allow_zero=True)

        # REST includes the still-forming current candle. It is not admitted as
        # strategy evidence until the Testnet server clock has passed its close.
        if close_time_ms >= venue_server_time_ms:
            continue

        row_bytes = row_payload.encode("utf-8")
        payload_sha256 = hashlib.sha256(row_bytes).hexdigest()
        fingerprint = _canonical_fingerprint(row)
        source_event_key = f"binance-spot:{config.symbol}:kline:1m:{open_time_ms}"
        try:
            closed_kline = MarketKline(
                schema_version="market-kline/v1",
                source_event_key=source_event_key,
                source_sequence=open_time_ms,
                symbol=config.symbol,
                interval="1m",
                open_time_ms=open_time_ms,
                close_time_ms=close_time_ms,
                event_time=_domain_time_from_millis(close_time_ms, name="close time"),
                received_time=received_time,
                open=open_price,
                high=high_price,
                low=low_price,
                close=close_price,
                volume=volume,
            )
        except ValueError as exc:
            raise BinancePublicProtocolError(str(exc)) from exc

        canonical_event = CanonicalEvent.create(
            schema="market-kline/v1",
            source=EventSource(system=config.generation_source_name, stream=stream_name),
            source_event_key=closed_kline.source_event_key,
            source_sequence=open_time_ms,
            event_time=closed_kline.event_time,
            received_time=received_time,
            correlation_id=generation_identity,
            causation_id=None,
            payload={
                "market_data_environment": config.market_data_environment.value,
                "source_endpoint": f"{config.rest_api_base_url}/v3/klines",
                "interval": "1m",
                "open_time_ms": open_time_ms,
                "close_time_ms": close_time_ms,
                "open": open_price,
                "high": high_price,
                "low": low_price,
                "close": close_price,
                "volume": volume,
                "source_payload": row_payload,
                "source_payload_sha256": payload_sha256,
            },
        )
        events.append(
            BinancePublicMarketEvent(
                schema_version="binance-public-market-event/v1",
                kind=MarketEventKind.KLINE,
                symbol=config.symbol,
                stream_name=stream_name,
                source_event_key=closed_kline.source_event_key,
                source_sequence_scope=stream_name,
                source_sequence=open_time_ms,
                exchange_event_time_ms=close_time_ms,
                exchange_trade_time_ms=None,
                received_time=received_time,
                generation_identity=generation_identity,
                source_payload=row_payload,
                source_payload_sha256=payload_sha256,
                content_fingerprint=fingerprint,
                canonical_event=canonical_event,
                trade=None,
                book_ticker=None,
                depth_diff=None,
                depth_update_range=None,
                closed_kline=closed_kline,
            )
        )

    return tuple(events)


def _depth_levels(value: Any, *, name: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list):
        raise BinancePublicProtocolError(f"{name} must be a JSON array")
    levels: list[tuple[str, str]] = []
    for level in value:
        if not isinstance(level, list) or len(level) != 2:
            raise BinancePublicProtocolError(f"{name} entries must be [price, quantity]")
        price = _decimal_string(level[0], name=f"{name}.price", allow_zero=False)
        quantity = _decimal_string(level[1], name=f"{name}.quantity", allow_zero=True)
        levels.append((price, quantity))
    return tuple(levels)


@dataclass(frozen=True)
class BinanceAggregateTradeReconciliationPolicy:
    max_aggregate_event_age_seconds: float
    max_websocket_receive_age_seconds: float
    max_rest_response_duration_seconds: float
    max_rest_latest_trade_age_seconds: float
    max_last_reconciled_aggregate_age_seconds: float
    reconciliation_deadline_seconds: float
    max_depth_event_age_seconds: float
    max_depth_receive_age_seconds: float
    max_aggregate_depth_event_skew_seconds: float
    max_exchange_future_skew_seconds: float
    rest_poll_interval_seconds: float
    rest_weight_budget_per_minute: int
    max_pending_aggregate_events: int
    pause_on_quiet_source: bool = False
    schema_version: str = field(
        default="binance-aggregate-trade-reconciliation-policy/v1",
        init=False,
    )

    def __post_init__(self) -> None:
        if type(self.pause_on_quiet_source) is not bool:
            raise TypeError("aggregate quiet-source policy must be boolean")
        for field_name in (
            "max_aggregate_event_age_seconds",
            "max_websocket_receive_age_seconds",
            "max_rest_response_duration_seconds",
            "max_rest_latest_trade_age_seconds",
            "max_last_reconciled_aggregate_age_seconds",
            "reconciliation_deadline_seconds",
            "max_depth_event_age_seconds",
            "max_depth_receive_age_seconds",
            "rest_poll_interval_seconds",
        ):
            value = getattr(self, field_name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError(f"{field_name} must be a positive finite duration")
        skew = self.max_aggregate_depth_event_skew_seconds
        if (
            isinstance(skew, bool)
            or not isinstance(skew, (int, float))
            or not math.isfinite(skew)
            or skew < 0
        ):
            raise ValueError("max_aggregate_depth_event_skew_seconds must be non-negative")
        future_skew = self.max_exchange_future_skew_seconds
        if (
            isinstance(future_skew, bool)
            or not isinstance(future_skew, (int, float))
            or not math.isfinite(future_skew)
            or future_skew < 0
        ):
            raise ValueError("max_exchange_future_skew_seconds must be non-negative")
        if (
            type(self.rest_weight_budget_per_minute) is not int
            or self.rest_weight_budget_per_minute < BINANCE_AGGREGATE_TRADES_REQUEST_WEIGHT
        ):
            raise ValueError("REST weight budget must cover one aggregate-trade request")
        if (
            type(self.max_pending_aggregate_events) is not int
            or self.max_pending_aggregate_events <= 0
        ):
            raise ValueError("max_pending_aggregate_events must be a positive integer")

    @cached_property
    def identity(self) -> str:
        return content_identity(
            self.schema_version,
            {
                "schema_version": self.schema_version,
                "max_aggregate_event_age_seconds": self.max_aggregate_event_age_seconds,
                "max_websocket_receive_age_seconds": self.max_websocket_receive_age_seconds,
                "max_rest_response_duration_seconds": self.max_rest_response_duration_seconds,
                "max_rest_latest_trade_age_seconds": self.max_rest_latest_trade_age_seconds,
                "max_last_reconciled_aggregate_age_seconds": (
                    self.max_last_reconciled_aggregate_age_seconds
                ),
                "reconciliation_deadline_seconds": self.reconciliation_deadline_seconds,
                "max_depth_event_age_seconds": self.max_depth_event_age_seconds,
                "max_depth_receive_age_seconds": self.max_depth_receive_age_seconds,
                "max_aggregate_depth_event_skew_seconds": (
                    self.max_aggregate_depth_event_skew_seconds
                ),
                "max_exchange_future_skew_seconds": self.max_exchange_future_skew_seconds,
                "rest_poll_interval_seconds": self.rest_poll_interval_seconds,
                "rest_weight_budget_per_minute": self.rest_weight_budget_per_minute,
                "max_pending_aggregate_events": self.max_pending_aggregate_events,
                **({"pause_on_quiet_source": True} if self.pause_on_quiet_source else {}),
            },
        )


@dataclass(frozen=True, slots=True)
class BinancePublicMarketDataConfig:
    symbol: str
    aggregate_trade_stream_enabled: bool = False
    raw_trade_stream_enabled: bool = True
    aggregate_trade_reconciliation_policy: BinanceAggregateTradeReconciliationPolicy | None = None
    depth_snapshot_limit: int = 500
    max_message_bytes: int = 256 * 1024
    max_snapshot_bytes: int = 2 * 1024 * 1024
    max_aggregate_trade_response_bytes: int = 2 * 1024 * 1024
    max_kline_response_bytes: int = 1024 * 1024
    max_buffered_frames: int = 256
    max_buffered_bytes: int = 2 * 1024 * 1024
    max_dedupe_entries: int = 4096
    max_event_age_seconds: float = 2.0
    max_exchange_event_age_seconds: float = 2.0
    max_exchange_future_skew_seconds: float = 1.0
    rotation_overlap_timeout_seconds: float = 30.0
    max_rotation_buffer_records: int = 512
    max_rotation_buffer_bytes: int = 2 * 1024 * 1024
    depth_bridge_timeout_seconds: float = 5.0
    max_snapshot_attempts: int = 3
    max_reconnects: int = 3
    max_depth_snapshot_recoveries: int = 0
    reconnect_initial_seconds: float = 0.25
    reconnect_max_seconds: float = 5.0
    connection_timeout_seconds: float = 10.0
    receive_poll_seconds: float = 0.25
    close_timeout_seconds: float = 5.0
    connection_lifetime_seconds: float = 23 * 60 * 60 + 50 * 60
    websocket_internal_queue_frames: int = 1
    kline_1m_enabled: bool = False
    market_data_environment: BinancePublicMarketDataEnvironment = (
        BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC
    )
    additional_bbo_symbols: tuple[str, ...] = ()
    testnet_kline_queue_age_seconds: float | None = None
    generation_mailbox_capacity: int = 1

    def __post_init__(self) -> None:
        if (
            type(self.generation_mailbox_capacity) is not int
            or not 1 <= self.generation_mailbox_capacity <= 16
        ):
            raise ValueError("generation mailbox capacity must be between 1 and 16")
        if isinstance(self.market_data_environment, str):
            try:
                object.__setattr__(
                    self,
                    "market_data_environment",
                    BinancePublicMarketDataEnvironment(self.market_data_environment),
                )
            except ValueError as exc:
                raise ValueError("unsupported Binance public market-data environment") from exc
        if not isinstance(self.market_data_environment, BinancePublicMarketDataEnvironment):
            raise TypeError("market_data_environment must select a fixed Binance endpoint set")
        if not re.fullmatch(r"[A-Z0-9]{1,20}", self.symbol):
            raise ValueError("symbol must be one uppercase Binance Spot symbol")
        if type(self.additional_bbo_symbols) is not tuple:
            raise TypeError("additional_bbo_symbols must be an immutable tuple")
        if any(
            not isinstance(symbol, str)
            or not re.fullmatch(r"[A-Z0-9]{1,20}", symbol)
            or symbol == self.symbol
            for symbol in self.additional_bbo_symbols
        ) or len(set(self.additional_bbo_symbols)) != len(self.additional_bbo_symbols):
            raise ValueError("additional BBO symbols must be distinct uppercase Spot symbols")
        if type(self.aggregate_trade_stream_enabled) is not bool:
            raise ValueError("aggregate_trade_stream_enabled must be a boolean")
        if type(self.raw_trade_stream_enabled) is not bool:
            raise ValueError("raw_trade_stream_enabled must be a boolean")
        if type(self.kline_1m_enabled) is not bool:
            raise ValueError("kline_1m_enabled must be a boolean")
        kline_limit = self.testnet_kline_queue_age_seconds
        if kline_limit is not None and (
            self.market_data_environment is not BinancePublicMarketDataEnvironment.TESTNET
            or not self.kline_1m_enabled
            or type(kline_limit) not in (int, float)
            or not math.isfinite(kline_limit)
            or kline_limit <= 0
        ):
            raise ValueError(
                "Testnet Kline queue age requires an enabled Testnet Kline stream and a positive limit"
            )
        if self.aggregate_trade_stream_enabled and (
            self.aggregate_trade_reconciliation_policy is None
        ):
            raise ValueError("aggregate trade stream requires an explicit reconciliation policy")
        if not self.aggregate_trade_stream_enabled and (
            self.aggregate_trade_reconciliation_policy is not None
        ):
            raise ValueError("aggregate trade reconciliation policy requires the aggregate stream")
        if (
            type(self.depth_snapshot_limit) is not int
            or not 1 <= self.depth_snapshot_limit <= BINANCE_DEPTH_MAX_SNAPSHOT_LEVELS
        ):
            raise ValueError("depth_snapshot_limit must be between 1 and 1000")
        for field_name in (
            "max_message_bytes",
            "max_snapshot_bytes",
            "max_aggregate_trade_response_bytes",
            "max_kline_response_bytes",
            "max_buffered_frames",
            "max_buffered_bytes",
            "max_dedupe_entries",
            "max_snapshot_attempts",
            "websocket_internal_queue_frames",
            "max_rotation_buffer_records",
            "max_rotation_buffer_bytes",
        ):
            if type(getattr(self, field_name)) is not int or getattr(self, field_name) <= 0:
                raise ValueError(f"{field_name} must be a positive integer")
        for field_name in (
            "max_event_age_seconds",
            "max_exchange_event_age_seconds",
            "rotation_overlap_timeout_seconds",
            "depth_bridge_timeout_seconds",
            "reconnect_initial_seconds",
            "reconnect_max_seconds",
            "connection_timeout_seconds",
            "receive_poll_seconds",
            "close_timeout_seconds",
            "connection_lifetime_seconds",
        ):
            value = getattr(self, field_name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError(f"{field_name} must be positive")
        future_skew = self.max_exchange_future_skew_seconds
        if (
            isinstance(future_skew, bool)
            or not isinstance(future_skew, (int, float))
            or not math.isfinite(future_skew)
            or future_skew < 0
        ):
            raise ValueError("max_exchange_future_skew_seconds must be non-negative")
        if self.max_buffered_bytes < self.max_message_bytes:
            raise ValueError("max_buffered_bytes must fit one max_message_bytes frame")
        if self.max_rotation_buffer_bytes < self.max_message_bytes:
            raise ValueError("max_rotation_buffer_bytes must fit one max_message_bytes frame")
        if self.reconnect_initial_seconds > self.reconnect_max_seconds:
            raise ValueError("reconnect_initial_seconds cannot exceed reconnect_max_seconds")
        if type(self.max_reconnects) is not int or self.max_reconnects < 0:
            raise ValueError("max_reconnects must be a non-negative integer")
        if (
            type(self.max_depth_snapshot_recoveries) is not int
            or not 0 <= self.max_depth_snapshot_recoveries <= 8
        ):
            raise ValueError("max_depth_snapshot_recoveries must be between 0 and 8")
        if self.connection_lifetime_seconds >= 24 * 60 * 60:
            raise ValueError("connection_lifetime_seconds must be below Binance's 24-hour limit")
        if self.connection_lifetime_seconds + self.rotation_overlap_timeout_seconds >= 24 * 60 * 60:
            raise ValueError("rotation lifetime plus overlap deadline must stay below 24 hours")

    @property
    def depth_stream_name(self) -> str:
        return f"{self.symbol.lower()}@depth@100ms"

    @property
    def websocket_endpoint(self) -> str:
        if self.market_data_environment is BinancePublicMarketDataEnvironment.TESTNET:
            return BINANCE_TESTNET_PUBLIC_WS_ENDPOINT
        return BINANCE_PUBLIC_WS_ENDPOINT

    @property
    def rest_api_base_url(self) -> str:
        return _rest_api_base_url(self.market_data_environment)

    @property
    def generation_source_name(self) -> str:
        if self.market_data_environment is BinancePublicMarketDataEnvironment.TESTNET:
            return "binance-testnet-public"
        return "binance-public"

    @property
    def stream_names(self) -> tuple[str, ...]:
        symbol = self.symbol.lower()
        streams = ((f"{symbol}@trade",) if self.raw_trade_stream_enabled else ()) + (
            f"{symbol}@bookTicker",
            self.depth_stream_name,
        )
        streams = (
            *streams,
            *(f"{item.lower()}@bookTicker" for item in self.additional_bbo_symbols),
        )
        if self.aggregate_trade_stream_enabled:
            streams = (*streams, f"{symbol}@aggTrade")
        if self.kline_1m_enabled:
            streams = (*streams, f"{symbol}@kline_1m")
        return streams

    @property
    def websocket_url(self) -> str:
        streams = "/".join(self.stream_names)
        query = urlencode({"streams": streams}, safe="/@")
        return f"{self.websocket_endpoint}/stream?{query}"


@dataclass(frozen=True, slots=True)
class BinanceHttpResponse:
    status_code: int
    headers: Mapping[str, str]
    body: bytes

    def __post_init__(self) -> None:
        if type(self.status_code) is not int:
            raise TypeError("status_code must be an integer")
        if not isinstance(self.body, bytes):
            raise TypeError("response body must be bytes")
        object.__setattr__(
            self,
            "headers",
            {str(key).lower(): str(value) for key, value in self.headers.items()},
        )


@dataclass(frozen=True, slots=True)
class BinanceDepthSnapshot:
    schema_version: str
    symbol: str
    limit: int
    last_update_id: int
    bids: tuple[tuple[str, str], ...]
    asks: tuple[tuple[str, str], ...]
    received_time: DomainTime
    source_payload: str
    source_payload_sha256: str

    def __post_init__(self) -> None:
        if self.schema_version != "binance-depth-snapshot/v1":
            raise ValueError("invalid Binance depth snapshot schema")
        if self.last_update_id <= 0 or self.limit <= 0:
            raise ValueError("depth snapshot identity and limit must be positive")
        if not self.symbol or not self.source_payload:
            raise ValueError("depth snapshot symbol and source payload are required")


@lru_cache(maxsize=256, typed=True)
def _aggregate_trade_rest_request_identity(
    *,
    endpoint: str,
    symbol: str,
    requested_from_id: int | None,
    limit: int,
    request_started_at: DomainTime,
) -> str:
    return content_identity(
        "binance-aggregate-trade-rest-request/v1",
        {
            "endpoint": endpoint,
            "symbol": symbol,
            "requested_from_id": requested_from_id,
            "limit": limit,
            "request_started_at": request_started_at,
        },
    )


def _aggregate_trade_rest_page_identity(
    *,
    request_identity: str,
    response_received_at: DomainTime,
    request_duration_seconds: float,
    source_payload_sha256: str,
) -> str:
    return content_identity(
        "binance-aggregate-trade-rest-page/v1",
        {
            "request_identity": request_identity,
            "response_received_at": response_received_at,
            "request_duration_seconds": request_duration_seconds,
            "source_payload_sha256": source_payload_sha256,
        },
    )


@dataclass(frozen=True, slots=True)
class BinanceAggregateTradeRestObservation:
    schema_version: str
    aggregate_trade: MarketAggregateTrade
    request_identity: str
    page_identity: str
    page_position: int
    endpoint: str
    requested_from_id: int | None
    limit: int
    request_started_at: DomainTime
    response_received_at: DomainTime
    request_duration_seconds: float
    source_row_payload: str
    source_row_payload_sha256: str
    page_source_payload_sha256: str

    def __post_init__(self) -> None:
        if self.schema_version != "binance-aggregate-trade-rest-observation/v2":
            raise ValueError("invalid aggregate-trade REST observation schema")
        if not isinstance(self.aggregate_trade, MarketAggregateTrade):
            raise TypeError("aggregate-trade REST observation requires a typed trade")
        if not self.request_identity.startswith("sha256:") or not self.page_identity.startswith(
            "sha256:"
        ):
            raise ValueError(
                "aggregate-trade REST observation identities must be content identities"
            )
        if type(self.page_position) is not int or self.page_position < 0:
            raise ValueError("aggregate-trade REST page position must be non-negative")
        if self.endpoint not in {
            BINANCE_AGGREGATE_TRADES_REST_ENDPOINT, BINANCE_TESTNET_AGGREGATE_TRADES_REST_ENDPOINT,
        }:
            raise ValueError("aggregate-trade REST observation endpoint must be fixed")
        if self.requested_from_id is not None and (
            type(self.requested_from_id) is not int or self.requested_from_id < 0
        ):
            raise ValueError("aggregate-trade REST fromId must be non-negative")
        if (
            type(self.limit) is not int
            or not 1 <= self.limit <= BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE
        ):
            raise ValueError("aggregate-trade REST limit is outside the documented range")
        if not isinstance(self.request_started_at, DomainTime) or not isinstance(
            self.response_received_at, DomainTime
        ):
            raise TypeError("aggregate-trade REST observation times must be domain times")
        if (
            isinstance(self.request_duration_seconds, bool)
            or not isinstance(self.request_duration_seconds, (int, float))
            or not math.isfinite(self.request_duration_seconds)
            or self.request_duration_seconds < 0
        ):
            raise ValueError("aggregate-trade REST request duration must be non-negative")
        if self.aggregate_trade.received_time != self.response_received_at:
            raise ValueError("aggregate-trade receive time must match its REST response")
        if not isinstance(self.source_row_payload, str) or not self.source_row_payload:
            raise ValueError("aggregate-trade REST observation requires its exact source row")
        if (
            self.source_row_payload_sha256
            != hashlib.sha256(self.source_row_payload.encode("utf-8")).hexdigest()
        ):
            raise ValueError("aggregate-trade REST source-row hash does not match")
        if not re.fullmatch(r"[a-f0-9]{64}", self.page_source_payload_sha256):
            raise ValueError("aggregate-trade REST page payload hash is invalid")


@dataclass(frozen=True, slots=True)
class BinanceAggregateTradeRestPage:
    schema_version: str
    symbol: str
    requested_from_id: int | None
    limit: int
    request_started_at: DomainTime
    response_received_at: DomainTime
    request_duration_seconds: float
    endpoint: str
    source_payload: str
    source_payload_sha256: str
    observations: tuple[BinanceAggregateTradeRestObservation, ...]

    def __post_init__(self) -> None:
        if self.schema_version != "binance-aggregate-trade-rest-page/v2":
            raise ValueError("invalid aggregate-trade REST page schema")
        if not re.fullmatch(r"[A-Z0-9]{1,20}", self.symbol):
            raise ValueError("aggregate-trade REST page symbol is invalid")
        if self.requested_from_id is not None and (
            type(self.requested_from_id) is not int or self.requested_from_id < 0
        ):
            raise ValueError("aggregate-trade REST fromId must be non-negative")
        if (
            type(self.limit) is not int
            or not 1 <= self.limit <= BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE
        ):
            raise ValueError("aggregate-trade REST limit is outside the documented range")
        if not isinstance(self.request_started_at, DomainTime) or not isinstance(
            self.response_received_at, DomainTime
        ):
            raise TypeError("aggregate-trade REST page times must be domain times")
        if (
            isinstance(self.request_duration_seconds, bool)
            or not isinstance(self.request_duration_seconds, (int, float))
            or not math.isfinite(self.request_duration_seconds)
            or self.request_duration_seconds < 0
        ):
            raise ValueError("aggregate-trade REST request duration must be non-negative")
        if self.endpoint not in {
            BINANCE_AGGREGATE_TRADES_REST_ENDPOINT, BINANCE_TESTNET_AGGREGATE_TRADES_REST_ENDPOINT,
        }:
            raise ValueError("aggregate-trade REST page endpoint must be fixed")
        if not self.source_payload or not isinstance(self.source_payload, str):
            raise ValueError("aggregate-trade REST page requires its exact source payload")
        expected_hash = hashlib.sha256(self.source_payload.encode("utf-8")).hexdigest()
        if self.source_payload_sha256 != expected_hash:
            raise ValueError("aggregate-trade REST page payload hash does not match")
        if not isinstance(self.observations, tuple) or len(self.observations) > self.limit:
            raise ValueError("aggregate-trade REST observations must be a bounded tuple")
        if any(
            not isinstance(item, BinanceAggregateTradeRestObservation) for item in self.observations
        ):
            raise TypeError("aggregate-trade REST page contains an invalid observation")
        source_rows = _json_array_item_payloads(self.source_payload)
        if len(source_rows) > self.limit:
            raise ValueError("aggregate-trade REST page source exceeds its row limit")
        for item in self.observations:
            if (
                item.aggregate_trade.symbol != self.symbol
                or item.endpoint != self.endpoint
                or item.requested_from_id != self.requested_from_id
                or item.limit != self.limit
                or item.request_started_at != self.request_started_at
                or item.response_received_at != self.response_received_at
                or item.request_duration_seconds != self.request_duration_seconds
                or item.request_identity != self.request_identity
                or item.page_identity != self.page_identity
            ):
                raise ValueError(
                    "aggregate-trade REST observation provenance does not match its page"
                )
            if (
                item.page_position >= len(source_rows)
                or item.source_row_payload != source_rows[item.page_position]
                or item.page_source_payload_sha256 != self.source_payload_sha256
            ):
                raise ValueError("aggregate-trade REST source-row provenance differs from its page")
        if tuple(item.page_position for item in self.observations) != tuple(
            sorted({item.page_position for item in self.observations})
        ):
            raise ValueError("aggregate-trade REST page positions must be unique and ordered")

    @property
    def request_identity(self) -> str:
        return _aggregate_trade_rest_request_identity(
            endpoint=self.endpoint,
            symbol=self.symbol,
            requested_from_id=self.requested_from_id,
            limit=self.limit,
            request_started_at=self.request_started_at,
        )

    @property
    def page_identity(self) -> str:
        return _aggregate_trade_rest_page_identity(
            request_identity=self.request_identity,
            response_received_at=self.response_received_at,
            request_duration_seconds=self.request_duration_seconds,
            source_payload_sha256=self.source_payload_sha256,
        )

    @property
    def next_from_id(self) -> int | None:
        if not self.observations:
            return None
        return self.observations[-1].aggregate_trade.aggregate_id + 1


@dataclass(frozen=True, slots=True)
class BinanceCaptureMetrics:
    observed_frames: int
    retained_events: int
    deduplicated_events: int
    anomalies: int
    source_bytes_retained: int
    maximum_buffered_frames: int
    maximum_buffered_bytes: int
    maximum_queue_age_milliseconds: int
    snapshot_covered_depth_frames: int = 0


@dataclass(frozen=True, slots=True)
class BinanceGenerationStarted:
    generation: MarketDataGeneration


@dataclass(frozen=True, slots=True)
class BinanceDepthSnapshotRecord:
    generation_identity: str
    snapshot: BinanceDepthSnapshot
    bridge_status: DepthDecision


@dataclass(frozen=True, slots=True)
class BinanceAggregateTradeObservationRecord:
    generation: MarketDataGeneration
    policy_identity: str
    observation: BinanceAggregateTradeRestObservation

    def __post_init__(self) -> None:
        if not isinstance(self.generation, MarketDataGeneration):
            raise TypeError("aggregate-trade observation requires its market-data generation")
        if (
            self.generation.source_name not in {"binance-public", "binance-testnet-public"}
            or self.generation.continuity != "new"
            or self.generation.predecessor_identity is not None
            or self.generation.ended_at is not None
        ):
            raise ValueError("aggregate-trade observations require the initial open generation")
        if not isinstance(self.policy_identity, str) or not self.policy_identity.startswith(
            "sha256:"
        ):
            raise ValueError("aggregate-trade observation requires a policy identity")
        if not isinstance(self.observation, BinanceAggregateTradeRestObservation):
            raise TypeError("aggregate-trade observation record requires REST provenance")
        expected_endpoint = (
            BINANCE_TESTNET_AGGREGATE_TRADES_REST_ENDPOINT
            if self.generation.source_name == "binance-testnet-public"
            else BINANCE_AGGREGATE_TRADES_REST_ENDPOINT
        )
        if self.observation.endpoint != expected_endpoint:
            raise ValueError("aggregate-trade REST endpoint conflicts with market generation")


@dataclass(frozen=True, slots=True)
class BinanceDepthDerivedBBOObservationRecord:
    generation: MarketDataGeneration
    policy_identity: str
    source_event: BinancePublicMarketEvent
    observation: DepthDerivedBBOObservation

    def __post_init__(self) -> None:
        if not isinstance(self.generation, MarketDataGeneration):
            raise TypeError("depth-derived BBO record requires its market-data generation")
        if (
            self.generation.source_name not in {"binance-public", "binance-testnet-public"}
            or self.generation.continuity != "new"
            or self.generation.predecessor_identity is not None
            or self.generation.ended_at is not None
        ):
            raise ValueError("depth-derived BBO observations require the initial open generation")
        if not isinstance(self.policy_identity, str) or not self.policy_identity.startswith(
            "sha256:"
        ):
            raise ValueError("depth-derived BBO observation requires a policy identity")
        if not isinstance(self.source_event, BinancePublicMarketEvent):
            raise TypeError("depth-derived BBO record requires its source depth diff")
        if not isinstance(self.observation, DepthDerivedBBOObservation):
            raise TypeError("depth-derived BBO record requires its typed observation")
        if (
            self.source_event.kind is not MarketEventKind.DEPTH_DIFF
            or self.source_event.depth_diff is None
            or self.source_event.generation_identity != self.generation.source_identity
            or self.observation.transport_generation_identity != self.generation.source_identity
            or self.source_event.source_payload_sha256 != self.observation.source_payload_identity
            or self.source_event.source_sequence != self.observation.final_update_id
            or self.source_event.symbol != self.observation.symbol
            or self.source_event.depth_update_range
            != (self.observation.first_update_id, self.observation.final_update_id)
            or self.source_event.exchange_event_time_ms is None
            or self.observation.event_time
            != _domain_time_from_millis(
                self.source_event.exchange_event_time_ms,
                name="depth event E",
            )
        ):
            raise ValueError("depth-derived BBO source provenance conflicts with its observation")


def binance_aggregate_trade_event(
    record: BinanceAggregateTradeObservationRecord,
) -> CanonicalEvent:
    """Build the canonical event from one REST-reconciled aggregate trade."""
    observation = record.observation
    trade = observation.aggregate_trade
    return CanonicalEvent.create(
        schema="binance-spot-aggregate-trade-rest/v1",
        source=EventSource(system=record.generation.source_name, stream="aggTrades-rest"),
        source_event_key=trade.source_event_key,
        source_sequence=trade.aggregate_id,
        event_time=trade.trade_time,
        received_time=trade.received_time,
        correlation_id=f"market:{trade.source_event_key}",
        causation_id=None,
        payload={
            "schema_version": trade.schema_version,
            "market_data_policy_identity": record.policy_identity,
            "symbol": trade.symbol,
            "aggregate_id": trade.aggregate_id,
            "first_trade_id": trade.first_trade_id,
            "last_trade_id": trade.last_trade_id,
            "trade_time": trade.trade_time.identity_payload(),
            "received_time": trade.received_time.identity_payload(),
            "price": trade.price,
            "quantity": trade.quantity,
            "buyer_is_maker": trade.buyer_is_maker,
            "is_best_match": trade.is_best_match,
            "source_payload": observation.source_row_payload,
            "source_payload_sha256": observation.source_row_payload_sha256,
            "rest_request_identity": observation.request_identity,
            "rest_page_identity": observation.page_identity,
            "rest_page_position": observation.page_position,
            "rest_endpoint": observation.endpoint,
            "rest_requested_from_id": observation.requested_from_id,
            "rest_limit": observation.limit,
            "rest_request_started_at": observation.request_started_at.identity_payload(),
            "rest_response_received_at": observation.response_received_at.identity_payload(),
            "rest_request_duration_seconds": str(observation.request_duration_seconds),
            "rest_page_payload_sha256": observation.page_source_payload_sha256,
        },
    )


def binance_depth_derived_bbo_event(
    record: BinanceDepthDerivedBBOObservationRecord,
) -> CanonicalEvent:
    """Build the canonical event from a sequence-validated bounded BBO."""
    observation = record.observation
    source_event = record.source_event
    return CanonicalEvent.create(
        schema="binance-spot-depth-derived-bbo/v1",
        source=EventSource(system=record.generation.source_name, stream="depth-derived-bbo"),
        source_event_key=observation.source_event_key,
        source_sequence=observation.source_sequence,
        event_time=observation.event_time,
        received_time=observation.received_time,
        correlation_id=f"market:{observation.source_event_key}",
        causation_id=None,
        payload={
            "market_data_policy_identity": record.policy_identity,
            "symbol": observation.symbol,
            "depth_generation_identity": observation.depth_generation_identity,
            "transport_generation_identity": observation.transport_generation_identity,
            "snapshot_identity": observation.snapshot_identity,
            "snapshot_last_update_id": observation.snapshot_last_update_id,
            "snapshot_limit": observation.snapshot_limit,
            "first_update_id": observation.first_update_id,
            "final_update_id": observation.final_update_id,
            "bid_price": observation.bid_price,
            "bid_quantity": observation.bid_quantity,
            "ask_price": observation.ask_price,
            "ask_quantity": observation.ask_quantity,
            "bid_coverage_bound": observation.bid_coverage_bound,
            "ask_coverage_bound": observation.ask_coverage_bound,
            "coverage_status": observation.coverage_status,
            "derivation_rule_version": observation.derivation_rule_version,
            "source_event_time": observation.event_time.identity_payload(),
            "source_received_time": observation.received_time.identity_payload(),
            "source_payload": source_event.source_payload,
            "source_payload_sha256": source_event.source_payload_sha256,
            "source_payload_identity": observation.source_payload_identity,
        },
    )


class BinanceDepthDerivedBBOState(str, Enum):
    UNINITIALIZED = "UNINITIALIZED"
    AWAITING_BRIDGE = "AWAITING_BRIDGE"
    READY = "READY"
    INVALIDATED = "INVALIDATED"


@dataclass(frozen=True, slots=True)
class BinanceDepthDerivedBBOOutcome:
    state: BinanceDepthDerivedBBOState
    observation: DepthDerivedBBOObservation | None = None
    detail: str | None = None
    deduplicated: bool = False
    snapshot_covered: bool = False

    @property
    def locally_ready(self) -> bool:
        return self.state is BinanceDepthDerivedBBOState.READY


class BinanceDepthDerivedBBOBook:
    _last_update_id: int | None
    _last_event_time: DomainTime | None
    _last_received_time: DomainTime | None
    _bids: dict[Decimal, tuple[str, str]]
    _asks: dict[Decimal, tuple[str, str]]

    def __init__(
        self,
        *,
        policy: BinanceAggregateTradeReconciliationPolicy,
        max_dedupe_entries: int,
    ) -> None:
        if not isinstance(policy, BinanceAggregateTradeReconciliationPolicy):
            raise TypeError("depth-derived BBO book requires an explicit market-data policy")
        if type(max_dedupe_entries) is not int or max_dedupe_entries <= 0:
            raise ValueError("depth-diff dedupe capacity must be a positive integer")
        self.policy = policy
        self.max_dedupe_entries = max_dedupe_entries
        self._reset()

    def install_snapshot(
        self,
        record: BinanceDepthSnapshotRecord,
        *,
        now: DomainTime,
    ) -> BinanceDepthDerivedBBOOutcome:
        if not isinstance(record, BinanceDepthSnapshotRecord):
            raise TypeError("depth-derived BBO book requires a typed snapshot record")
        if not isinstance(now, DomainTime):
            raise TypeError("depth-derived BBO snapshot time must be a domain time")
        snapshot = record.snapshot
        if not isinstance(snapshot, BinanceDepthSnapshot):
            return self._invalidate("depth snapshot record has no typed snapshot")
        if not isinstance(snapshot.received_time, DomainTime):
            return self._invalidate("depth snapshot receive time is invalid")
        snapshot_receive_age = (now.value - snapshot.received_time.value).total_seconds()
        if snapshot_receive_age < 0:
            return self._invalidate("depth snapshot receive time is future-dated")
        if snapshot_receive_age > self.policy.max_depth_receive_age_seconds:
            return self._invalidate("depth snapshot receive time is stale")
        if type(record.generation_identity) is not str or not record.generation_identity:
            return self._invalidate("depth snapshot transport generation identity is invalid")
        if record.bridge_status is not DepthDecision.ACCEPT:
            return self._invalidate("depth snapshot did not pass the connector bridge")
        if (
            snapshot.schema_version != "binance-depth-snapshot/v1"
            or type(snapshot.symbol) is not str
            or not snapshot.symbol
            or type(snapshot.limit) is not int
            or not 1 <= snapshot.limit <= BINANCE_DEPTH_MAX_SNAPSHOT_LEVELS
            or type(snapshot.last_update_id) is not int
            or snapshot.last_update_id <= 0
            or type(snapshot.source_payload) is not str
            or not snapshot.source_payload
        ):
            return self._invalidate("depth snapshot identity or limit is invalid")
        source_payload_sha256 = hashlib.sha256(snapshot.source_payload.encode("utf-8")).hexdigest()
        if source_payload_sha256 != snapshot.source_payload_sha256:
            return self._invalidate("depth snapshot payload identity does not match")
        if (
            type(snapshot.bids) is not tuple
            or type(snapshot.asks) is not tuple
            or len(snapshot.bids) > snapshot.limit
            or len(snapshot.asks) > snapshot.limit
        ):
            return self._invalidate("depth snapshot levels exceed the requested limit")
        try:
            bids = self._snapshot_levels(snapshot.bids)
            asks = self._snapshot_levels(snapshot.asks)
        except BinancePublicProtocolError as exc:
            return self._invalidate(f"depth snapshot levels are invalid: {exc}")
        if not bids or not asks:
            return self._invalidate("depth snapshot must contain known bid and ask levels")

        self._reset()
        self._symbol = snapshot.symbol
        self._transport_generation_identity = record.generation_identity
        self._snapshot_last_update_id = snapshot.last_update_id
        self._snapshot_limit = snapshot.limit
        self._snapshot_identity = content_identity(
            "binance-depth-snapshot/v1",
            {
                "symbol": snapshot.symbol,
                "limit": snapshot.limit,
                "last_update_id": snapshot.last_update_id,
                "source_payload_sha256": snapshot.source_payload_sha256,
                "received_time": snapshot.received_time.value.isoformat(),
            },
        )
        self._depth_generation_identity = content_identity(
            "binance-depth-derived-generation/v1",
            {
                "symbol": snapshot.symbol,
                "transport_generation_identity": record.generation_identity,
                "snapshot_identity": self._snapshot_identity,
                "policy_identity": self.policy.identity,
                "max_dedupe_entries": self.max_dedupe_entries,
                "max_tracked_levels_per_side": BINANCE_DEPTH_MAX_TRACKED_LEVELS,
            },
        )
        self._last_update_id = snapshot.last_update_id
        self._bids = bids
        self._asks = asks
        self._bid_coverage = min(bids)
        self._ask_coverage = max(asks)
        self._bid_coverage_text = bids[self._bid_coverage][0]
        self._ask_coverage_text = asks[self._ask_coverage][0]
        self._state = BinanceDepthDerivedBBOState.AWAITING_BRIDGE
        return self._outcome(detail="waiting for the first diff to bridge the snapshot")

    def apply_diff(
        self,
        event: BinancePublicMarketEvent,
        *,
        now: DomainTime,
    ) -> BinanceDepthDerivedBBOOutcome:
        if not isinstance(event, BinancePublicMarketEvent):
            raise TypeError("depth-derived BBO book accepts Binance public market events")
        if not isinstance(now, DomainTime):
            raise TypeError("depth-derived BBO event time must be a domain time")
        if self._state is BinanceDepthDerivedBBOState.UNINITIALIZED:
            raise ValueError("depth diff arrived before a snapshot")
        if self._state is BinanceDepthDerivedBBOState.INVALIDATED:
            return self._outcome(
                detail=self._invalid_detail or "depth generation requires a new snapshot"
            )
        if (
            event.kind is not MarketEventKind.DEPTH_DIFF
            or event.depth_diff is None
            or event.depth_update_range is None
            or event.symbol != self._symbol
            or event.generation_identity != self._transport_generation_identity
        ):
            return self._invalidate("depth diff does not match the installed snapshot")
        if (
            not isinstance(event.received_time, DomainTime)
            or type(event.depth_update_range) is not tuple
            or len(event.depth_update_range) != 2
            or any(type(update_id) is not int for update_id in event.depth_update_range)
        ):
            return self._invalidate("depth diff timestamps or update range are invalid")
        first_update_id, final_update_id = event.depth_update_range
        if (
            event.stream_name != f"{event.symbol.lower()}@depth@100ms"
            or event.source_event_key != f"{event.stream_name}:update:{final_update_id}"
            or type(event.source_payload) is not str
            or not event.source_payload
            or event.source_payload_sha256
            != hashlib.sha256(event.source_payload.encode("utf-8")).hexdigest()
        ):
            return self._invalidate("depth diff source payload identity is inconsistent")
        try:
            event_time = _domain_time_from_millis(
                event.exchange_event_time_ms,
                name="depth event E",
            )
        except BinancePublicProtocolError:
            return self._invalidate("depth diff exchange event time is invalid")
        if (
            event.depth_diff.schema_version != "market-depth-diff/v1"
            or type(event.source_sequence) is not int
            or type(event.depth_diff.source_sequence) is not int
            or type(event.depth_diff.update_id) is not int
            or first_update_id <= 0
            or final_update_id <= 0
            or first_update_id > final_update_id
            or event.source_sequence != final_update_id
            or event.depth_diff.source_sequence != final_update_id
            or event.depth_diff.source_event_key != event.source_event_key
            or event.depth_diff.symbol != event.symbol
            or event.depth_diff.update_id != final_update_id
            or event.depth_diff.event_time != event_time
            or event.depth_diff.received_time != event.received_time
        ):
            return self._invalidate("depth diff identity or event time is inconsistent")
        diff_identity = content_identity(
            "binance-depth-diff-source-content/v1",
            {
                "source_event_key": event.source_event_key,
                "symbol": event.symbol,
                "exchange_event_time_ms": event.exchange_event_time_ms,
                "depth_update_range": [first_update_id, final_update_id],
                "source_payload_sha256": event.source_payload_sha256,
                "bids": [list(level) for level in event.depth_diff.bids],
                "asks": [list(level) for level in event.depth_diff.asks],
            },
        )
        expected_identity = (
            event.source_event_key,
            (first_update_id, final_update_id),
            diff_identity,
        )
        applied_identity = self._applied_diffs.get(final_update_id)
        keyed_identity = self._applied_diff_keys.get(event.source_event_key)
        if applied_identity is not None or keyed_identity is not None:
            if applied_identity == expected_identity and keyed_identity == (
                first_update_id,
                final_update_id,
                diff_identity,
            ):
                return self._outcome(deduplicated=True)
            return self._invalidate(
                "depth diff reuses an applied source identity with conflicting content"
            )
        if final_update_id <= self._snapshot_last_update_id:
            return self._outcome(
                detail="depth diff is covered by the installed snapshot",
                snapshot_covered=True,
            )
        freshness_failure = self._freshness_failure(
            event_time=event_time,
            received_time=event.received_time,
            now=now,
        )
        if freshness_failure is not None:
            return self._invalidate(freshness_failure)
        if self._last_update_id is None or final_update_id <= self._last_update_id:
            return self._invalidate("depth diff is stale or does not advance the applied update ID")
        next_update_id = self._last_update_id + 1
        if not first_update_id <= next_update_id <= final_update_id:
            return self._invalidate("depth diff does not bridge the next required update ID")

        try:
            bids = self._apply_levels(
                self._bids,
                event.depth_diff.bids,
                coverage_bound=self._bid_coverage,
                is_bid=True,
            )
            asks = self._apply_levels(
                self._asks,
                event.depth_diff.asks,
                coverage_bound=self._ask_coverage,
                is_bid=False,
            )
        except BinancePublicProtocolError as exc:
            return self._invalidate(f"depth diff levels are invalid: {exc}")
        if not bids or not asks:
            affected_side = "both" if not bids and not asks else "bid" if not bids else "ask"
            self._record_invalidation_diagnostic(
                event,
                affected_side=affected_side,
                bid_level_count=len(bids),
                ask_level_count=len(asks),
                bid_level_count_before=len(self._bids),
                ask_level_count_before=len(self._asks),
            )
            return self._invalidate("depth diff exhausted known levels on one side")
        if (
            len(bids) > BINANCE_DEPTH_MAX_TRACKED_LEVELS
            or len(asks) > BINANCE_DEPTH_MAX_TRACKED_LEVELS
        ):
            return self._invalidate("depth book exceeded the supported tracked-level bound")
        best_bid = max(bids)
        best_ask = min(asks)
        if best_bid < self._bid_coverage or best_ask > self._ask_coverage:
            affected_side = "bid" if best_bid < self._bid_coverage else "ask"
            self._record_invalidation_diagnostic(
                event,
                affected_side=affected_side,
                bid_level_count=len(bids),
                ask_level_count=len(asks),
                bid_level_count_before=len(self._bids),
                ask_level_count_before=len(self._asks),
            )
            return self._invalidate("depth-derived best quote exceeds initial snapshot coverage")
        if best_bid >= best_ask:
            return self._invalidate("depth-derived book is crossed or locked")
        bid_price, bid_quantity = bids[best_bid]
        ask_price, ask_quantity = asks[best_ask]
        observation = DepthDerivedBBOObservation(
            schema_version="market-depth-derived-bbo/v1",
            source_event_key=(
                f"binance-depth-derived-bbo:{self._symbol}:"
                f"{self._depth_generation_identity}:{final_update_id}"
            ),
            source_sequence_scope=f"depth-derived:{self._depth_generation_identity}",
            source_sequence=final_update_id,
            symbol=self._symbol,
            depth_generation_identity=self._depth_generation_identity,
            transport_generation_identity=self._transport_generation_identity,
            snapshot_identity=self._snapshot_identity,
            snapshot_last_update_id=self._snapshot_last_update_id,
            snapshot_limit=self._snapshot_limit,
            first_update_id=first_update_id,
            final_update_id=final_update_id,
            event_time=event_time,
            received_time=event.received_time,
            bid_price=bid_price,
            bid_quantity=bid_quantity,
            ask_price=ask_price,
            ask_quantity=ask_quantity,
            bid_coverage_bound=self._bid_coverage_text,
            ask_coverage_bound=self._ask_coverage_text,
            coverage_status="WITHIN_INITIAL_SNAPSHOT",
            derivation_rule_version="binance-depth-derived-bbo/v1",
            source_payload_identity=event.source_payload_sha256,
        )
        self._bids = bids
        self._asks = asks
        self._last_update_id = final_update_id
        self._last_event_time = event_time
        self._last_received_time = event.received_time
        self._applied_diffs[final_update_id] = expected_identity
        self._applied_diff_keys[event.source_event_key] = (
            first_update_id,
            final_update_id,
            diff_identity,
        )
        if len(self._applied_diffs) > self.max_dedupe_entries:
            oldest_update_id, oldest_identity = self._applied_diffs.popitem(last=False)
            self._applied_diff_keys.pop(oldest_identity[0], None)
        self._state = BinanceDepthDerivedBBOState.READY
        return self._outcome(observation=observation)

    def check_freshness(self, *, now: DomainTime) -> BinanceDepthDerivedBBOOutcome:
        if not isinstance(now, DomainTime):
            raise TypeError("depth-derived BBO freshness time must be a domain time")
        if self._state is not BinanceDepthDerivedBBOState.READY:
            return self._outcome(detail=self._invalid_detail)
        if self._last_event_time is None or self._last_received_time is None:
            return self._invalidate("ready depth book has no latest observation time")
        freshness_failure = self._freshness_failure(
            event_time=self._last_event_time,
            received_time=self._last_received_time,
            now=now,
        )
        if freshness_failure is not None:
            return self._invalidate(freshness_failure)
        return self._outcome()

    @staticmethod
    def _snapshot_levels(
        levels: tuple[tuple[str, str], ...],
    ) -> dict[Decimal, tuple[str, str]]:
        result: dict[Decimal, tuple[str, str]] = {}
        for level in levels:
            if type(level) is not tuple or len(level) != 2:
                raise BinancePublicProtocolError("snapshot entries must be price/quantity pairs")
            price, quantity = level
            price_text = _decimal_string(price, name="snapshot.price", allow_zero=False)
            quantity_text = _decimal_string(quantity, name="snapshot.quantity", allow_zero=False)
            price_value = Decimal(price_text)
            if price_value in result:
                raise BinancePublicProtocolError("snapshot repeats a price level")
            result[price_value] = (price_text, quantity_text)
        return result

    @staticmethod
    def _apply_levels(
        current: dict[Decimal, tuple[str, str]],
        updates: tuple[tuple[str, str], ...],
        *,
        coverage_bound: Decimal,
        is_bid: bool,
    ) -> dict[Decimal, tuple[str, str]]:
        if type(updates) is not tuple:
            raise BinancePublicProtocolError("depth levels must be a tuple")
        result = current.copy()
        seen_prices: set[Decimal] = set()
        for level in updates:
            if type(level) is not tuple or len(level) != 2:
                raise BinancePublicProtocolError("depth entries must be price/quantity pairs")
            price, quantity = level
            price_text = _decimal_string(price, name="depth.price", allow_zero=False)
            quantity_text = _decimal_string(quantity, name="depth.quantity", allow_zero=True)
            price_value = Decimal(price_text)
            if price_value in seen_prices:
                raise BinancePublicProtocolError("depth update repeats a price level")
            seen_prices.add(price_value)
            if (is_bid and price_value < coverage_bound) or (
                not is_bid and price_value > coverage_bound
            ):
                continue
            if Decimal(quantity_text) == 0:
                result.pop(price_value, None)
            else:
                result[price_value] = (price_text, quantity_text)
        return result

    def _reset(self) -> None:
        self._state = BinanceDepthDerivedBBOState.UNINITIALIZED
        self._symbol = ""
        self._transport_generation_identity = ""
        self._depth_generation_identity = ""
        self._snapshot_identity = ""
        self._snapshot_last_update_id = 0
        self._snapshot_limit = 0
        self._last_update_id = None
        self._last_event_time = None
        self._last_received_time = None
        self._bids = {}
        self._asks = {}
        self._bid_coverage = Decimal(0)
        self._ask_coverage = Decimal(0)
        self._bid_coverage_text = ""
        self._ask_coverage_text = ""
        self._applied_diffs: OrderedDict[int, tuple[str, tuple[int, int], str]] = OrderedDict()
        self._applied_diff_keys: dict[str, tuple[int, int, str]] = {}
        self._invalid_detail: str | None = None
        self._last_invalidation_diagnostic: dict[str, int | str] | None = None

    @property
    def last_invalidation_diagnostic(self) -> Mapping[str, int | str] | None:
        if self._last_invalidation_diagnostic is None:
            return None
        return dict(self._last_invalidation_diagnostic)

    def _record_invalidation_diagnostic(
        self,
        event: BinancePublicMarketEvent,
        *,
        affected_side: str,
        bid_level_count: int,
        ask_level_count: int,
        bid_level_count_before: int,
        ask_level_count_before: int,
    ) -> None:
        if event.depth_update_range is None:
            return
        first_update_id, final_update_id = event.depth_update_range
        self._last_invalidation_diagnostic = {
            "transport_generation_identity": self._transport_generation_identity,
            "depth_generation_identity": self._depth_generation_identity,
            "snapshot_identity": self._snapshot_identity,
            "snapshot_last_update_id": self._snapshot_last_update_id,
            "bid_coverage_bound": self._bid_coverage_text,
            "ask_coverage_bound": self._ask_coverage_text,
            "diff_first_update_id": first_update_id,
            "diff_final_update_id": final_update_id,
            "source_event_identity": event.source_event_key,
            "affected_side": affected_side,
            "bid_level_count": bid_level_count,
            "ask_level_count": ask_level_count,
            "bid_level_count_before": bid_level_count_before,
            "ask_level_count_before": ask_level_count_before,
        }

    def _freshness_failure(
        self,
        *,
        event_time: DomainTime,
        received_time: DomainTime,
        now: DomainTime,
    ) -> str | None:
        event_age = (now.value - event_time.value).total_seconds()
        receive_age = (now.value - received_time.value).total_seconds()
        event_to_receive_age = (received_time.value - event_time.value).total_seconds()
        if event_age > self.policy.max_depth_event_age_seconds:
            return (
                "depth diff exchange event time is stale; "
                f"event_age_seconds={event_age:.6f}; "
                f"receive_age_seconds={receive_age:.6f}; "
                f"event_to_receive_seconds={event_to_receive_age:.6f}"
            )
        if event_age < -self.policy.max_exchange_future_skew_seconds:
            return "depth diff exchange event time is future-dated"
        if event_to_receive_age < -self.policy.max_exchange_future_skew_seconds:
            return "depth event time exceeds the configured future skew"
        if receive_age > self.policy.max_depth_receive_age_seconds:
            return "depth diff receive time is stale"
        if receive_age < 0:
            return "depth diff receive time is future-dated"
        return None

    def _invalidate(self, detail: str) -> BinanceDepthDerivedBBOOutcome:
        self._state = BinanceDepthDerivedBBOState.INVALIDATED
        self._invalid_detail = detail
        return self._outcome(detail=detail)

    def _outcome(
        self,
        *,
        observation: DepthDerivedBBOObservation | None = None,
        detail: str | None = None,
        deduplicated: bool = False,
        snapshot_covered: bool = False,
    ) -> BinanceDepthDerivedBBOOutcome:
        return BinanceDepthDerivedBBOOutcome(
            state=self._state,
            observation=observation,
            detail=detail,
            deduplicated=deduplicated,
            snapshot_covered=snapshot_covered,
        )


@dataclass(frozen=True, slots=True)
class BinanceConnectorIncident:
    generation_identity: str
    incident: MarketIncident
    fatal: bool


@dataclass(frozen=True, slots=True)
class BinanceGenerationClosed:
    generation: MarketDataGeneration
    depth_decision: DepthDecision
    quality: CaptureQuality
    metrics: BinanceCaptureMetrics


BinanceConnectorRecord = (
    BinanceGenerationStarted
    | BinanceDepthSnapshotRecord
    | BinancePublicMarketEvent
    | BinanceAggregateTradeObservationRecord
    | BinanceDepthDerivedBBOObservationRecord
    | BinanceConnectorIncident
    | BinanceGenerationClosed
)
_ConnectorRecord = TypeVar("_ConnectorRecord", bound=BinanceConnectorRecord)


@dataclass(frozen=True, slots=True)
class _PlannedRotationRequested:
    generation_identity: str
    deadline_monotonic: float


@dataclass(frozen=True, slots=True)
class _GenerationConnectionReady:
    generation_identity: str
    ready_order: int


@dataclass(frozen=True, slots=True)
class _GenerationMarketEvent:
    event: BinancePublicMarketEvent
    received_order: int
    received_monotonic: float


class _WorkerDone:
    pass


_WORKER_DONE = _WorkerDone()


class _RotationHandoff:
    def __init__(self) -> None:
        self.decided = threading.Event()
        self.accepted = False
        self.failure_kind: str | None = None
        self.failure_detail: str | None = None
        self._lock = threading.Lock()

    def accept(self) -> None:
        with self._lock:
            if self.decided.is_set():
                return
            self.accepted = True
            self.decided.set()

    def reject(self, kind: str, detail: str) -> None:
        with self._lock:
            if self.decided.is_set():
                return
            self.failure_kind = kind
            self.failure_detail = detail
            self.decided.set()


@dataclass(slots=True)
class _PostHandoffContinuity:
    event_fingerprints: dict[tuple[str, str], str]
    highest_sequences: dict[str, int]
    expires_at_monotonic: float

    def classify(self, event: BinancePublicMarketEvent, now: float) -> str:
        if now >= self.expires_at_monotonic:
            self.event_fingerprints.clear()

        key = (event.source_sequence_scope, event.source_event_key)
        previous = self.event_fingerprints.get(key)
        if previous is not None:
            return "DUPLICATE" if previous == event.content_fingerprint else "CONTRADICTION"

        highest = self.highest_sequences.get(event.source_sequence_scope)
        if highest is not None and event.source_sequence <= highest:
            return "OUT_OF_ORDER"

        self.highest_sequences[event.source_sequence_scope] = event.source_sequence
        return "ACCEPT"


class _GenerationWorker:
    def __init__(
        self,
        records: Iterator[
            BinanceConnectorRecord
            | _PlannedRotationRequested
            | _GenerationConnectionReady
            | _GenerationMarketEvent
        ],
        *,
        rotation_control: _RotationHandoff,
        rotation_armed: threading.Event,
        cancel_event: threading.Event,
        incoming_continuity: str,
        mailbox_capacity: int,
    ) -> None:
        self.records = records
        self.rotation_control = rotation_control
        self.rotation_armed = rotation_armed
        self.cancel_event = cancel_event
        self.abandoned_event = threading.Event()
        self.incoming_continuity = incoming_continuity
        self.mailbox: queue.Queue[
            BinanceConnectorRecord
            | _PlannedRotationRequested
            | _GenerationConnectionReady
            | _GenerationMarketEvent
        ] = queue.Queue(maxsize=mailbox_capacity)
        self.done = threading.Event()
        self.error: BaseException | None = None
        self.cleanup_error: BaseException | None = None
        self.thread = threading.Thread(
            target=self._run,
            name=f"binance-public-generation-worker-{id(self):x}",
            daemon=True,
        )
        self.thread.start()

    def _publish(
        self,
        record: BinanceConnectorRecord
        | _PlannedRotationRequested
        | _GenerationConnectionReady
        | _GenerationMarketEvent,
    ) -> bool:
        while not self.abandoned_event.is_set():
            try:
                self.mailbox.put(record, timeout=0.05)
            except queue.Full:
                continue
            return True
        return False

    def _run(self) -> None:
        try:
            for record in self.records:
                if self.abandoned_event.is_set():
                    self._retain_abandoned_failure(record)
                    continue
                if not self._publish(record):
                    if self.abandoned_event.is_set():
                        self._retain_abandoned_failure(record)
                        continue
                    break
        except BaseException as exc:
            if self.abandoned_event.is_set():
                if self.cleanup_error is None:
                    self.cleanup_error = exc
            else:
                self.error = exc
        finally:
            close = getattr(self.records, "close", None)
            if callable(close):
                try:
                    close()
                except BaseException as exc:
                    if self.abandoned_event.is_set():
                        if self.cleanup_error is None:
                            self.cleanup_error = exc
                    elif self.error is None:
                        self.error = exc
            self.done.set()

    def _retain_abandoned_failure(self, record: object) -> None:
        if (
            self.cleanup_error is None
            and isinstance(record, BinanceConnectorIncident)
            and record.incident.kind in {"SOCKET_CLOSE_FAILED", "READER_SHUTDOWN_TIMEOUT"}
        ):
            self.cleanup_error = RuntimeError(f"{record.incident.kind}: {record.incident.detail}")

    def receive(
        self, timeout: float
    ) -> (
        BinanceConnectorRecord
        | _PlannedRotationRequested
        | _GenerationConnectionReady
        | _GenerationMarketEvent
        | _WorkerDone
        | None
    ):
        try:
            return self.mailbox.get(timeout=timeout)
        except queue.Empty:
            if self.done.is_set():
                if self.error is not None:
                    raise self.error
                if self.cleanup_error is not None:
                    raise RuntimeError(
                        f"generation worker cleanup failed: {self.cleanup_error}"
                    ) from self.cleanup_error
                return _WORKER_DONE
            return None

    def cancel(self) -> None:
        self.cancel_event.set()

    def abandon(self) -> None:
        self.cancel_event.set()
        self.abandoned_event.set()

    def join(self, timeout: float) -> None:
        self.thread.join(timeout=timeout)

    def ensure_stopped(self) -> None:
        if self.thread.is_alive():
            raise RuntimeError(
                f"generation worker {self.thread.name} did not stop within its cleanup timeout"
            )
        if self.cleanup_error is not None:
            raise RuntimeError(
                f"generation worker {self.thread.name} cleanup failed: {self.cleanup_error}"
            ) from self.cleanup_error


@dataclass(slots=True)
class _PlannedRotationOutcome:
    accepted: bool
    successor: _GenerationWorker | None
    successor_start: BinanceGenerationStarted | None
    predecessor_closed: BinanceGenerationClosed | None
    post_handoff_continuity: _PostHandoffContinuity | None
    stop_retries: bool
    successor_rotation_pending: bool


class BinancePublicTransportError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class BinancePublicKlineReadUnavailable(BinancePublicTransportError):
    """A public Kline read failed at the network boundary."""


class BinancePublicWebSocketSession(Protocol):
    def recv(self, timeout: float) -> str | bytes | None: ...

    def close(self) -> None: ...


class BinancePublicWebSocketTransport(Protocol):
    def connect(
        self, url: str, *, config: BinancePublicMarketDataConfig
    ) -> BinancePublicWebSocketSession: ...


class BinancePublicDepthRestTransport(Protocol):
    def get_depth_snapshot(
        self,
        *,
        symbol: str,
        limit: int,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> BinanceHttpResponse: ...


class BinancePublicAggregateTradesRestTransport(Protocol):
    def get_aggregate_trades(
        self,
        *,
        symbol: str,
        from_id: int | None,
        limit: int,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> BinanceHttpResponse: ...


class BinancePublicKlineRestTransport(Protocol):
    market_data_environment: BinancePublicMarketDataEnvironment

    def get_klines(
        self,
        *,
        symbol: str,
        interval: str,
        limit: int,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> BinanceHttpResponse: ...


class _RejectBinancePublicRestRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, endpoint_name: str) -> None:
        super().__init__()
        self.endpoint_name = endpoint_name

    def redirect_request(
        self,
        request: urllib.request.Request,
        file_pointer: Any,
        code: int,
        message: str,
        headers: Any,
        new_url: str,
    ) -> urllib.request.Request:
        retry_after = headers.get("Retry-After") if headers is not None else None
        suffix = f"; Retry-After={retry_after}" if retry_after is not None else ""
        raise BinancePublicTransportError(
            f"public {self.endpoint_name} endpoint refused HTTP redirect "
            f"{code} before following it{suffix}",
            status_code=code,
            retry_after=retry_after,
        )


class WebsocketsBinancePublicTransport:
    def connect(
        self, url: str, *, config: BinancePublicMarketDataConfig
    ) -> BinancePublicWebSocketSession:
        try:
            from websockets.sync.client import connect
        except ImportError as exc:
            raise BinancePublicTransportError(
                "the locked websockets package is required for public Binance streams"
            ) from exc
        try:
            return connect(
                url,
                open_timeout=config.connection_timeout_seconds,
                close_timeout=config.close_timeout_seconds,
                max_size=config.max_message_bytes,
                max_queue=config.websocket_internal_queue_frames,
                ping_interval=20,
                ping_timeout=60,
                proxy=None,
            )
        except Exception as exc:
            throttle = _websocket_handshake_throttle(exc)
            if throttle is None:
                raise
            status_code, retry_after = throttle
            retry_detail = (
                f"; Binance Retry-After={retry_after} seconds" if retry_after is not None else ""
            )
            raise BinancePublicTransportError(
                f"Binance WebSocket handshake returned HTTP {status_code}{retry_detail}",
                status_code=status_code,
                retry_after=retry_after,
            ) from exc


class UrllibBinancePublicDepthRestTransport:
    def __init__(
        self,
        *,
        market_data_environment: BinancePublicMarketDataEnvironment = (
            BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC
        ),
    ) -> None:
        if not isinstance(market_data_environment, BinancePublicMarketDataEnvironment):
            raise TypeError("public REST transport requires a fixed Binance endpoint set")
        self.market_data_environment = market_data_environment
        self._rest_api_base_url = _rest_api_base_url(market_data_environment)
        self._rest_host = urlsplit(self._rest_api_base_url).netloc.lower()

    def get_depth_snapshot(
        self,
        *,
        symbol: str,
        limit: int,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> BinanceHttpResponse:
        if not re.fullmatch(r"[A-Z0-9]{1,20}", symbol):
            raise ValueError("symbol must be one uppercase Binance Spot symbol")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("public depth limit must be between 1 and 1000")
        if timeout_seconds <= 0 or max_response_bytes <= 0:
            raise ValueError("timeout and response byte limit must be positive")
        query = urlencode({"symbol": symbol, "limit": limit})
        url = f"{self._rest_api_base_url}/v3/depth?{query}"
        request = urllib.request.Request(
            url,
            method="GET",
            headers={"Accept": "application/json"},
        )
        try:
            opener = urllib.request.build_opener(_RejectBinancePublicRestRedirect("depth"))
            with opener.open(request, timeout=timeout_seconds) as response:
                body = response.read(max_response_bytes + 1)
                response_url = response.geturl()
                parsed_url = urlsplit(response_url)
                if (
                    parsed_url.scheme != "https"
                    or parsed_url.netloc.lower() != self._rest_host
                    or parsed_url.path != "/api/v3/depth"
                ):
                    raise BinancePublicTransportError(
                        "public depth endpoint redirected outside the fixed Binance market-data route"
                    )
                return BinanceHttpResponse(
                    status_code=int(response.status),
                    headers=dict(response.headers.items()),
                    body=body,
                )
        except urllib.error.HTTPError as exc:
            return BinanceHttpResponse(
                status_code=int(exc.code),
                headers=dict((exc.headers or {}).items()),
                body=exc.read(max_response_bytes + 1),
            )
        except (
            urllib.error.URLError,
            socket.timeout,
            TimeoutError,
            ConnectionError,
            OSError,
        ) as exc:
            raise BinancePublicTransportError("public Binance depth request failed") from exc


class UrllibBinancePublicAggregateTradesRestTransport:
    def __init__(
        self,
        *,
        market_data_environment: BinancePublicMarketDataEnvironment = (
            BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC
        ),
    ) -> None:
        if not isinstance(market_data_environment, BinancePublicMarketDataEnvironment):
            raise TypeError("public REST transport requires a fixed Binance endpoint set")
        self._rest_api_base_url = _rest_api_base_url(market_data_environment)
        self._rest_host = urlsplit(self._rest_api_base_url).netloc.lower()

    def get_aggregate_trades(
        self,
        *,
        symbol: str,
        from_id: int | None,
        limit: int,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> BinanceHttpResponse:
        if not re.fullmatch(r"[A-Z0-9]{1,20}", symbol):
            raise ValueError("symbol must be one uppercase Binance Spot symbol")
        if from_id is not None and (type(from_id) is not int or from_id < 0):
            raise ValueError("aggregate-trade fromId must be a non-negative integer")
        if type(limit) is not int or not 1 <= limit <= BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE:
            raise ValueError("aggregate-trade REST limit must be between 1 and 1000")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("aggregate-trade REST timeout must be positive")
        if type(max_response_bytes) is not int or max_response_bytes <= 0:
            raise ValueError("aggregate-trade REST response byte limit must be positive")

        query: dict[str, int | str] = {"symbol": symbol}
        if from_id is not None:
            query["fromId"] = from_id
        query["limit"] = limit
        url = f"{self._rest_api_base_url}/v3/aggTrades?{urlencode(query)}"
        return self._get(url, timeout_seconds=timeout_seconds, max_response_bytes=max_response_bytes)

    def _get(
        self, url: str, *, timeout_seconds: float, max_response_bytes: int
    ) -> BinanceHttpResponse:
        request = urllib.request.Request(
            url,
            method="GET",
            headers={"Accept": "application/json"},
        )
        try:
            opener = urllib.request.build_opener(
                _RejectBinancePublicRestRedirect("aggregate trades")
            )
            with opener.open(request, timeout=timeout_seconds) as response:
                body = response.read(max_response_bytes + 1)
                response_url = response.geturl()
                parsed_url = urlsplit(response_url)
                if (
                    parsed_url.scheme != "https"
                    or parsed_url.netloc.lower() != self._rest_host
                    or parsed_url.path != "/api/v3/aggTrades"
                ):
                    raise BinancePublicTransportError(
                        "public aggregate trades endpoint redirected outside the fixed "
                        "Binance market-data route"
                    )
                return BinanceHttpResponse(
                    status_code=int(response.status),
                    headers=dict(response.headers.items()),
                    body=body,
                )
        except urllib.error.HTTPError as exc:
            return BinanceHttpResponse(
                status_code=int(exc.code),
                headers=dict((exc.headers or {}).items()),
                body=exc.read(max_response_bytes + 1),
            )
        except (
            urllib.error.URLError,
            socket.timeout,
            TimeoutError,
            ConnectionError,
            OSError,
        ) as exc:
            raise BinancePublicTransportError(
                "public Binance aggregate-trade request failed"
            ) from exc


class PersistentBinancePublicAggregateTradesRestTransport(
    UrllibBinancePublicAggregateTradesRestTransport
):
    """Reuse the fixed public HTTPS connection across a serial Paper poller."""

    def __init__(self) -> None:
        super().__init__()
        self._connection: http.client.HTTPSConnection | None = None

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def _get(
        self, url: str, *, timeout_seconds: float, max_response_bytes: int
    ) -> BinanceHttpResponse:
        request = urlsplit(url)
        if self._connection is None:
            self._connection = http.client.HTTPSConnection(self._rest_host, timeout=timeout_seconds)
        connection = self._connection
        connection.timeout = timeout_seconds
        if connection.sock is not None:
            connection.sock.settimeout(timeout_seconds)
        try:
            connection.request(
                "GET", f"{request.path}?{request.query}", headers={"Accept": "application/json"}
            )
            response = connection.getresponse()
            try:
                body = response.read(max_response_bytes + 1)
                result = BinanceHttpResponse(response.status, dict(response.getheaders()), body)
                if response.will_close or len(body) > max_response_bytes:
                    self.close()
                return result
            finally:
                response.close()
        except (OSError, http.client.HTTPException) as exc:
            self.close()
            raise BinancePublicTransportError(
                "public Binance aggregate-trade request failed"
            ) from exc


class UrllibBinancePublicKlineRestTransport:
    def __init__(
        self,
        *,
        market_data_environment: BinancePublicMarketDataEnvironment = (
            BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC
        ),
    ) -> None:
        if not isinstance(market_data_environment, BinancePublicMarketDataEnvironment):
            raise TypeError("public REST transport requires a fixed Binance endpoint set")
        self.market_data_environment = market_data_environment
        self._rest_api_base_url = _rest_api_base_url(market_data_environment)
        self._rest_host = urlsplit(self._rest_api_base_url).netloc.lower()

    def get_klines(
        self,
        *,
        symbol: str,
        interval: str,
        limit: int,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> BinanceHttpResponse:
        if not re.fullmatch(r"[A-Z0-9]{1,20}", symbol):
            raise ValueError("symbol must be one uppercase Binance Spot symbol")
        if interval != "1m":
            raise ValueError("only Binance Spot 1m Klines are supported for runtime bootstrap")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Kline REST limit must be between 1 and 1000")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("Kline REST timeout must be positive")
        if type(max_response_bytes) is not int or max_response_bytes <= 0:
            raise ValueError("Kline REST response byte limit must be positive")

        query = urlencode({"symbol": symbol, "interval": interval, "limit": limit})
        url = f"{self._rest_api_base_url}/v3/klines?{query}"
        request = urllib.request.Request(
            url,
            method="GET",
            headers={"Accept": "application/json"},
        )
        try:
            opener = urllib.request.build_opener(_RejectBinancePublicRestRedirect("Klines"))
            with opener.open(request, timeout=timeout_seconds) as response:
                body = response.read(max_response_bytes + 1)
                parsed_url = urlsplit(response.geturl())
                expected_path = f"{urlsplit(self._rest_api_base_url).path}/v3/klines"
                if (
                    parsed_url.scheme != "https"
                    or parsed_url.netloc.lower() != self._rest_host
                    or parsed_url.path != expected_path
                ):
                    raise BinancePublicTransportError(
                        "public Kline endpoint left the configured Binance market-data route"
                    )
                return BinanceHttpResponse(
                    status_code=int(response.status),
                    headers=dict(response.headers.items()),
                    body=body,
                )
        except urllib.error.HTTPError as exc:
            return BinanceHttpResponse(
                status_code=int(exc.code),
                headers=dict((exc.headers or {}).items()),
                body=exc.read(max_response_bytes + 1),
            )
        except (
            urllib.error.URLError,
            socket.timeout,
            TimeoutError,
            ConnectionError,
            OSError,
        ) as exc:
            raise BinancePublicKlineReadUnavailable("public Binance Kline request failed") from exc


@dataclass(frozen=True, slots=True)
class _ReceivedFrame:
    raw_message: str | bytes
    received_time: DomainTime
    received_monotonic: float
    arrival_order: int
    byte_count: int
    payload_sha256: str


@dataclass(frozen=True, slots=True)
class _QueueFailure:
    kind: str
    detail: str


@dataclass(slots=True)
class _GenerationCaptureStats:
    retained_events: int = 0
    deduplicated_events: int = 0
    incidents: int = 0
    source_bytes_retained: int = 0
    maximum_queue_age_milliseconds: int = 0
    snapshot_covered_depth_frames: int = 0


class _FrameQueueError(RuntimeError):
    def __init__(self, failure: _QueueFailure) -> None:
        super().__init__(failure.detail)
        self.failure = failure


class _FrameBuffer:
    def __init__(self, *, max_frames: int, max_bytes: int, max_message_bytes: int) -> None:
        self._max_frames = max_frames
        self._max_bytes = max_bytes
        self._max_message_bytes = max_message_bytes
        self._condition = threading.Condition()
        self._frames: deque[_ReceivedFrame] = deque()
        self._queued_bytes = 0
        self._held_frame_ids: set[int] = set()
        self._held_bytes = 0
        self._observed = 0
        self._maximum_frames = 0
        self._maximum_bytes = 0
        self._failure: _QueueFailure | None = None
        self._closed = False
        self._receive_error: str | None = None

    def append(self, frame: _ReceivedFrame) -> bool:
        with self._condition:
            self._observed += 1
            if frame.byte_count > self._max_message_bytes:
                self._failure = _QueueFailure(
                    "OVERSIZED_FRAME",
                    f"frame bytes {frame.byte_count} exceed configured limit",
                )
            elif (
                len(self._frames) + len(self._held_frame_ids) + 1 > self._max_frames
                or self._queued_bytes + self._held_bytes + frame.byte_count > self._max_bytes
            ):
                self._failure = _QueueFailure(
                    "BACKPRESSURE_OVERFLOW",
                    f"frame buffer exceeded its {self._max_frames}-frame/"
                    f"{self._max_bytes}-byte limit; "
                    f"queued_frames={len(self._frames)}; held_frames={len(self._held_frame_ids)}; "
                    f"queued_bytes={self._queued_bytes}; held_bytes={self._held_bytes}; "
                    f"incoming_frame_bytes={frame.byte_count}; "
                    f"observed_frames={self._observed}; "
                    f"peak_frames={self._maximum_frames}; peak_bytes={self._maximum_bytes}",
                )
            if self._failure is not None:
                self._closed = True
                self._condition.notify_all()
                return False
            self._frames.append(frame)
            self._queued_bytes += frame.byte_count
            self._update_peaks()
            self._condition.notify_all()
            return True

    def close(self, error: BaseException | None = None) -> None:
        with self._condition:
            self._closed = True
            if error is not None and self._receive_error is None:
                self._receive_error = type(error).__name__
            self._condition.notify_all()

    def fail(self, kind: str, detail: str, *, observed_frame: bool = False) -> None:
        with self._condition:
            if observed_frame:
                self._observed += 1
            if self._failure is None:
                self._failure = _QueueFailure(kind, detail)
            self._closed = True
            self._condition.notify_all()

    def snapshot(self) -> tuple[_ReceivedFrame, ...]:
        with self._condition:
            self._raise_failure()
            return tuple(self._frames)

    def pop(
        self,
        timeout_seconds: float,
        *,
        hold_for_replay: bool = False,
    ) -> _ReceivedFrame | None:
        with self._condition:
            self._raise_failure()
            if not self._frames and not self._closed:
                self._condition.wait(timeout_seconds)
            self._raise_failure()
            if self._frames:
                frame = self._frames.popleft()
                self._queued_bytes -= frame.byte_count
                if hold_for_replay:
                    self._held_frame_ids.add(id(frame))
                    self._held_bytes += frame.byte_count
                    self._update_peaks()
                return frame
            if self._receive_error is not None:
                raise _FrameQueueError(
                    _QueueFailure("WEBSOCKET_RECEIVE_ERROR", self._receive_error)
                )
            if self._closed:
                return None
            return None

    def release_held(self, frame: _ReceivedFrame) -> None:
        with self._condition:
            identity = id(frame)
            if identity not in self._held_frame_ids:
                raise RuntimeError("frame is not held for bootstrap replay")
            self._held_frame_ids.remove(identity)
            self._held_bytes -= frame.byte_count
            if self._held_bytes < 0:
                raise RuntimeError("held frame byte accounting underflow")
            self._condition.notify_all()

    def wait_for_change(self, timeout_seconds: float) -> None:
        with self._condition:
            self._condition.wait(timeout_seconds)

    def stats(self) -> tuple[int, int, int, int, int]:
        with self._condition:
            return (
                self._observed,
                self._maximum_frames,
                self._maximum_bytes,
                self._queued_bytes,
                len(self._frames) + len(self._held_frame_ids),
            )

    def is_closed(self) -> bool:
        with self._condition:
            return self._closed

    def has_queued_frames(self) -> bool:
        with self._condition:
            return bool(self._frames)

    def _raise_failure(self) -> None:
        if self._failure is not None:
            raise _FrameQueueError(self._failure)

    def _update_peaks(self) -> None:
        self._maximum_frames = max(
            self._maximum_frames,
            len(self._frames) + len(self._held_frame_ids),
        )
        self._maximum_bytes = max(
            self._maximum_bytes,
            self._queued_bytes + self._held_bytes,
        )


class _DepthBootstrapError(RuntimeError):
    def __init__(
        self,
        kind: str,
        detail: str,
        *,
        event_identity: str | None = None,
    ) -> None:
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
        self.event_identity = event_identity


def _utc_now() -> DomainTime:
    return DomainTime(datetime.now(timezone.utc))


def _frame_from_message(
    raw_message: str | bytes,
    *,
    wall_clock: Callable[[], DomainTime],
    monotonic_clock: Callable[[], float],
    arrival_order_clock: Callable[[], int],
) -> _ReceivedFrame:
    arrival_order = arrival_order_clock()
    if isinstance(raw_message, bytes):
        raw_bytes = raw_message
    elif isinstance(raw_message, str):
        try:
            raw_bytes = raw_message.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise BinancePublicProtocolError("WebSocket text frame is not valid UTF-8") from exc
    else:
        raise BinancePublicProtocolError("WebSocket frame must be text or bytes")
    return _ReceivedFrame(
        raw_message=raw_message,
        received_time=wall_clock(),
        received_monotonic=monotonic_clock(),
        arrival_order=arrival_order,
        byte_count=len(raw_bytes),
        payload_sha256=hashlib.sha256(raw_bytes).hexdigest(),
    )


def _receive_frames(
    session: BinancePublicWebSocketSession,
    buffer: _FrameBuffer,
    *,
    config: BinancePublicMarketDataConfig,
    stop_event: threading.Event,
    wall_clock: Callable[[], DomainTime],
    monotonic_clock: Callable[[], float],
    arrival_order_clock: Callable[[], int],
    diagnostic_observer: Callable[[Mapping[str, int | str]], None] | None = None,
) -> None:
    try:
        while not stop_event.is_set():
            try:
                message = session.recv(config.receive_poll_seconds)
            except TimeoutError:
                continue
            if message is None:
                return
            try:
                frame = _frame_from_message(
                    message,
                    wall_clock=wall_clock,
                    monotonic_clock=monotonic_clock,
                    arrival_order_clock=arrival_order_clock,
                )
            except BinancePublicProtocolError as exc:
                buffer.fail("MALFORMED_FRAME", str(exc), observed_frame=True)
                return
            if not buffer.append(frame):
                return
            if diagnostic_observer is not None:
                observed, peak_frames, peak_bytes, queued_bytes, queued_frames = buffer.stats()
                _emit_market_diagnostic(
                    diagnostic_observer,
                    "raw_frame_received",
                    stream=_best_effort_configured_stream_name(frame.raw_message, config=config)
                    or "unknown",
                    observed_frames=observed,
                    raw_queue_depth_frames=queued_frames,
                    raw_queue_peak_frames=peak_frames,
                    raw_queue_peak_bytes=peak_bytes,
                    raw_queue_bytes=queued_bytes,
                )
    except Exception as exc:
        buffer.close(exc)
    finally:
        buffer.close()


def _inspect_combined_message(
    raw_message: str | bytes,
    *,
    config: BinancePublicMarketDataConfig,
) -> tuple[str, dict[str, Any]]:
    _, _, wrapper = _decode_json(raw_message)
    stream_name = wrapper.get("stream")
    data = wrapper.get("data")
    if type(stream_name) is not str or not isinstance(data, dict):
        raise BinancePublicProtocolError("combined stream frame must contain stream and data")
    if stream_name == "!serverShutdown" and data.get("e") == "serverShutdown":
        return stream_name, data
    if stream_name not in config.stream_names:
        raise BinancePublicProtocolError("frame is outside the configured public subscriptions")
    if data.get("s") != config.symbol:
        raise BinancePublicProtocolError("frame symbol does not match the configured Spot symbol")
    return stream_name, data


def _emit_market_diagnostic(
    observer: Callable[[Mapping[str, int | str]], None] | None,
    event: str,
    **fields: int | str,
) -> None:
    """Best-effort bounded labels and counters; diagnostics never gate ingestion."""
    if observer is None:
        return
    try:
        observer({"event": event, **fields})
    except Exception:
        # A diagnostic sink must not change market-data admission or safety.
        return


def _emit_frame_delivery_diagnostic(
    observer: Callable[[Mapping[str, int | str]], None] | None,
    *,
    frame: _ReceivedFrame,
    buffer: _FrameBuffer,
    config: BinancePublicMarketDataConfig,
    age_seconds: float,
    limit_seconds: float,
    stale: bool = False,
) -> None:
    observed, peak_frames, peak_bytes, queued_bytes, queued_frames = buffer.stats()
    _emit_market_diagnostic(
        observer,
        "raw_frame_delivered",
        stream=_best_effort_configured_stream_name(frame.raw_message, config=config) or "unknown",
        residence_ms=max(0, int(age_seconds * 1000)),
        queue_age_limit_ms=round(limit_seconds * 1000),
        stale=int(stale),
        observed_frames=observed,
        raw_queue_depth_frames=queued_frames,
        raw_queue_peak_frames=peak_frames,
        raw_queue_peak_bytes=peak_bytes,
        raw_queue_bytes=queued_bytes,
    )


def _best_effort_configured_stream_name(
    raw_message: str | bytes,
    *,
    config: BinancePublicMarketDataConfig,
) -> str | None:
    """Return only a configured stream name for safe pre-parse diagnostics."""
    try:
        _, _, wrapper = _decode_json(raw_message)
    except (BinancePublicProtocolError, TypeError, UnicodeDecodeError, ValueError):
        return None
    stream_name = wrapper.get("stream")
    if type(stream_name) is str and stream_name in config.stream_names:
        return stream_name
    return None


def _stale_frame_diagnostic(
    frame: _ReceivedFrame,
    *,
    age_seconds: float,
    config: BinancePublicMarketDataConfig,
    limit_seconds: float,
    phase: str,
    stream_name: str | None = None,
    extra: str = "",
) -> str:
    safe_stream_name = stream_name or _best_effort_configured_stream_name(
        frame.raw_message,
        config=config,
    )
    return (
        f"queue_age_ms={age_seconds * 1000:.3f}; "
        f"limit_ms={limit_seconds * 1000:.3f}; "
        f"clock_domain=monotonic; phase={phase}; "
        f"stream={safe_stream_name or 'unavailable'}" + (f"; {extra}" if extra else "")
    )


def _frame_queue_age_limit(
    raw_message: str | bytes,
    config: BinancePublicMarketDataConfig,
) -> float:
    limit = config.testnet_kline_queue_age_seconds
    if limit is None:
        return config.max_event_age_seconds
    try:
        stream_name, data = _inspect_combined_message(raw_message, config=config)
    except BinancePublicProtocolError:
        return config.max_event_age_seconds
    kline = data.get("k")
    if (
        stream_name == f"{config.symbol.lower()}@kline_1m"
        and data.get("e") == "kline"
        and isinstance(kline, dict)
        and kline.get("s") == config.symbol
        and kline.get("i") == "1m"
        and type(kline.get("x")) is bool
        and type(kline.get("t")) is int
        and kline["t"] > 0
        and kline["t"] % 60_000 == 0
        and type(kline.get("T")) is int
        and kline["T"] == kline["t"] + 59_999
    ):
        return limit
    return config.max_event_age_seconds


def parse_binance_depth_snapshot(
    response: BinanceHttpResponse,
    *,
    symbol: str,
    limit: int,
    max_response_bytes: int,
    received_time: DomainTime,
) -> BinanceDepthSnapshot:
    if response.status_code != 200:
        retry_after = response.headers.get("retry-after")
        throttle_detail = (
            f"; Binance Retry-After={retry_after} seconds" if retry_after is not None else ""
        )
        raise BinancePublicTransportError(
            f"public depth endpoint returned HTTP {response.status_code}{throttle_detail}",
            status_code=response.status_code,
            retry_after=retry_after,
        )
    if len(response.body) > max_response_bytes:
        raise BinancePublicProtocolError("public depth snapshot exceeded its byte limit")
    source_payload, source_bytes, payload = _decode_json(response.body)
    last_update_id = _required_int(payload, "lastUpdateId")
    bids = _depth_levels(payload.get("bids"), name="bids")
    asks = _depth_levels(payload.get("asks"), name="asks")
    if len(bids) > limit or len(asks) > limit:
        raise BinancePublicProtocolError("public depth snapshot exceeded its requested level limit")
    return BinanceDepthSnapshot(
        schema_version="binance-depth-snapshot/v1",
        symbol=symbol,
        limit=limit,
        last_update_id=last_update_id,
        bids=bids,
        asks=asks,
        received_time=received_time,
        source_payload=source_payload,
        source_payload_sha256=hashlib.sha256(source_bytes).hexdigest(),
    )


def parse_binance_aggregate_trade_rest_page(
    response: BinanceHttpResponse,
    *,
    symbol: str,
    requested_from_id: int | None,
    limit: int,
    request_started_at: DomainTime,
    response_received_at: DomainTime,
    request_duration_seconds: float,
    max_response_bytes: int,
    market_data_environment: BinancePublicMarketDataEnvironment = (
        BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC
    ),
) -> BinanceAggregateTradeRestPage:
    if not re.fullmatch(r"[A-Z0-9]{1,20}", symbol):
        raise ValueError("symbol must be one uppercase Binance Spot symbol")
    if requested_from_id is not None and (
        type(requested_from_id) is not int or requested_from_id < 0
    ):
        raise ValueError("aggregate-trade fromId must be a non-negative integer")
    if type(limit) is not int or not 1 <= limit <= BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE:
        raise ValueError("aggregate-trade REST limit must be between 1 and 1000")
    if not isinstance(request_started_at, DomainTime) or not isinstance(
        response_received_at, DomainTime
    ):
        raise TypeError("aggregate-trade REST request and response times must be domain times")
    if (
        isinstance(request_duration_seconds, bool)
        or not isinstance(request_duration_seconds, (int, float))
        or not math.isfinite(request_duration_seconds)
        or request_duration_seconds < 0
    ):
        raise ValueError("aggregate-trade REST request duration must be non-negative")
    if type(max_response_bytes) is not int or max_response_bytes <= 0:
        raise ValueError("aggregate-trade REST response byte limit must be positive")
    if response.status_code != 200:
        retry_after = response.headers.get("retry-after")
        throttle_detail = (
            f"; Binance Retry-After={retry_after} seconds" if retry_after is not None else ""
        )
        raise BinancePublicTransportError(
            f"public aggregate trades endpoint returned HTTP {response.status_code}"
            f"{throttle_detail}",
            status_code=response.status_code,
            retry_after=retry_after,
        )
    if len(response.body) > max_response_bytes:
        raise BinancePublicProtocolError("public aggregate-trade response exceeded its byte limit")
    source_payload, source_bytes, payload = _decode_json_value(response.body)
    if type(payload) is not list:
        raise BinancePublicProtocolError("public aggregate-trade response must be a JSON array")
    if len(payload) > limit:
        raise BinancePublicProtocolError(
            "public aggregate-trade response exceeded its requested row limit"
        )
    source_rows = _json_array_item_payloads(source_payload)
    if len(source_rows) != len(payload):
        raise BinancePublicProtocolError(
            "aggregate-trade response row provenance does not match its JSON array"
        )

    endpoint = f"{_rest_api_base_url(market_data_environment)}/v3/aggTrades"
    payload_hash = hashlib.sha256(source_bytes).hexdigest()
    request_identity = _aggregate_trade_rest_request_identity(
        endpoint=endpoint,
        symbol=symbol,
        requested_from_id=requested_from_id,
        limit=limit,
        request_started_at=request_started_at,
    )
    page_identity = _aggregate_trade_rest_page_identity(
        request_identity=request_identity,
        response_received_at=response_received_at,
        request_duration_seconds=request_duration_seconds,
        source_payload_sha256=payload_hash,
    )
    observations: list[BinanceAggregateTradeRestObservation] = []
    seen_by_id: dict[int, MarketAggregateTrade] = {}
    previous_id: int | None = None
    for page_position, item in enumerate(payload):
        if not isinstance(item, dict):
            raise BinancePublicProtocolError(
                f"aggregate-trade response row {page_position} must be a JSON object"
            )
        aggregate_id = _required_nonnegative_int(item, "a")
        first_trade_id = _required_nonnegative_int(item, "f")
        last_trade_id = _required_nonnegative_int(item, "l")
        if first_trade_id > last_trade_id:
            raise BinancePublicProtocolError(
                f"aggregate-trade response row {page_position} has an inverted trade-ID range"
            )
        if requested_from_id is not None and aggregate_id < requested_from_id:
            raise BinancePublicProtocolError(
                f"aggregate-trade response row {page_position} is below requested fromId"
            )
        if previous_id is not None and aggregate_id < previous_id:
            raise BinancePublicProtocolError("aggregate-trade response IDs regress within the page")
        previous_id = aggregate_id

        buyer_is_maker = item.get("m")
        if type(buyer_is_maker) is not bool:
            raise BinancePublicProtocolError(
                f"aggregate-trade response row {page_position} m must be a JSON boolean"
            )
        is_best_match = item.get("M")
        if type(is_best_match) is not bool:
            raise BinancePublicProtocolError(
                f"aggregate-trade response row {page_position} M must be a JSON boolean"
            )
        trade = MarketAggregateTrade(
            schema_version="market-aggregate-trade/v1",
            source_event_key=f"binance-spot:{symbol}:aggregate:{aggregate_id}",
            source_sequence=aggregate_id,
            symbol=symbol,
            aggregate_id=aggregate_id,
            first_trade_id=first_trade_id,
            last_trade_id=last_trade_id,
            trade_time=_domain_time_from_millis(
                _required_int(item, "T"),
                name=f"aggregate-trade response row {page_position} T",
            ),
            received_time=response_received_at,
            price=_decimal_string(item.get("p"), name="p", allow_zero=False),
            quantity=_decimal_string(item.get("q"), name="q", allow_zero=False),
            buyer_is_maker=buyer_is_maker,
            is_best_match=is_best_match,
        )
        previous = seen_by_id.get(aggregate_id)
        if previous is not None:
            if previous.normalized_content_identity != trade.normalized_content_identity:
                raise BinancePublicProtocolError(
                    f"aggregate trade ID {aggregate_id} has conflicting normalized content"
                )
            continue
        seen_by_id[aggregate_id] = trade
        observations.append(
            BinanceAggregateTradeRestObservation(
                schema_version="binance-aggregate-trade-rest-observation/v2",
                aggregate_trade=trade,
                request_identity=request_identity,
                page_identity=page_identity,
                page_position=page_position,
                endpoint=endpoint,
                requested_from_id=requested_from_id,
                limit=limit,
                request_started_at=request_started_at,
                response_received_at=response_received_at,
                request_duration_seconds=request_duration_seconds,
                source_row_payload=source_rows[page_position],
                source_row_payload_sha256=hashlib.sha256(
                    source_rows[page_position].encode("utf-8")
                ).hexdigest(),
                page_source_payload_sha256=payload_hash,
            )
        )

    return BinanceAggregateTradeRestPage(
        schema_version="binance-aggregate-trade-rest-page/v2",
        symbol=symbol,
        requested_from_id=requested_from_id,
        limit=limit,
        request_started_at=request_started_at,
        response_received_at=response_received_at,
        request_duration_seconds=request_duration_seconds,
        endpoint=endpoint,
        source_payload=source_payload,
        source_payload_sha256=payload_hash,
        observations=tuple(observations),
    )


class BinanceAggregateTradeReconciliationState(str, Enum):
    OBSERVED = "OBSERVED"
    CROSS_SOURCE_MATCHED = "CROSS_SOURCE_MATCHED"
    UNVERIFIED = "UNVERIFIED"
    STALE = "STALE"
    QUIET = "QUIET"
    CONFLICT = "CONFLICT"
    UNRECOVERABLE = "UNRECOVERABLE"


@dataclass(frozen=True, slots=True)
class BinanceAggregateTradeReconciliationSnapshot:
    schema_version: str
    reconciliation_identity: str
    policy_identity: str
    state: BinanceAggregateTradeReconciliationState
    locally_ready: bool
    cursor: int | None
    next_from_id: int | None
    pending_aggregate_ids: tuple[int, ...]
    last_reconciled_aggregate_id: int | None
    last_reconciled_trade_time: DomainTime | None
    detail: str | None

    def __post_init__(self) -> None:
        if self.schema_version != "binance-aggregate-trade-reconciliation/v1":
            raise ValueError("invalid aggregate-trade reconciliation snapshot schema")
        if not self.reconciliation_identity.startswith(
            "sha256:"
        ) or not self.policy_identity.startswith("sha256:"):
            raise ValueError("aggregate-trade reconciliation identities must be content identities")
        if self.cursor is not None and (type(self.cursor) is not int or self.cursor < 0):
            raise ValueError("aggregate-trade reconciliation cursor must be non-negative")
        if self.next_from_id is not None and (
            type(self.next_from_id) is not int or self.next_from_id < 0
        ):
            raise ValueError("aggregate-trade reconciliation fromId must be non-negative")
        if self.pending_aggregate_ids != tuple(sorted(set(self.pending_aggregate_ids))):
            raise ValueError("pending aggregate IDs must be unique and ordered")
        if self.locally_ready and (
            self.state
            not in {
                BinanceAggregateTradeReconciliationState.OBSERVED,
                BinanceAggregateTradeReconciliationState.CROSS_SOURCE_MATCHED,
            }
            or self.pending_aggregate_ids
        ):
            raise ValueError("failed or pending aggregate-trade input cannot be locally ready")


@dataclass(frozen=True, slots=True)
class BinanceAggregateTradeReconciliationResult:
    snapshot: BinanceAggregateTradeReconciliationSnapshot
    newly_reconciled: tuple[BinanceAggregateTradeRestObservation, ...] = ()


@dataclass(frozen=True, slots=True)
class _PendingAggregateTrade:
    event: BinancePublicMarketEvent
    first_observed_monotonic: float


class BinanceAggregateTradeReconciler:
    def __init__(
        self,
        *,
        symbol: str,
        policy: BinanceAggregateTradeReconciliationPolicy,
    ) -> None:
        if not re.fullmatch(r"[A-Z0-9]{1,20}", symbol):
            raise ValueError("symbol must be one uppercase Binance Spot symbol")
        if not isinstance(policy, BinanceAggregateTradeReconciliationPolicy):
            raise TypeError("aggregate-trade reconciliation requires an explicit policy")
        self.symbol = symbol
        self.policy = policy
        self.reconciliation_identity = content_identity(
            "binance-aggregate-trade-reconciliation/v1",
            {"symbol": symbol, "policy_identity": policy.identity},
        )
        self._state = BinanceAggregateTradeReconciliationState.UNVERIFIED
        self._detail: str | None = "aggregate-trade bootstrap has not completed"
        self._failed = False
        self._bootstrap_started = False
        self._overlap_verified = False
        self._anchor_trade: MarketAggregateTrade | None = None
        self._cursor: int | None = None
        self._last_reconciled_trade: MarketAggregateTrade | None = None
        self._rest_records: OrderedDict[int, BinanceAggregateTradeRestObservation] = OrderedDict()
        self._uncommitted_rest: dict[int, BinanceAggregateTradeRestObservation] = {}
        self._pending: dict[int, _PendingAggregateTrade] = {}
        self._has_cross_source_match = False
        self._waiting_for_fresh_bootstrap = False

    @property
    def next_from_id(self) -> int | None:
        if not self._bootstrap_started or self._anchor_trade is None:
            return None
        if not self._overlap_verified:
            return self._anchor_trade.aggregate_id
        if self._cursor is None:
            return min(self._pending) if self._pending else None
        delayed_pending = [
            aggregate_id for aggregate_id in self._pending if aggregate_id <= self._cursor
        ]
        if delayed_pending:
            return min(delayed_pending)
        return self._cursor + 1

    def begin_recovery(
        self,
        last_committed_trade: MarketAggregateTrade,
        *,
        now: DomainTime,
        monotonic_now: float,
    ) -> BinanceAggregateTradeReconciliationSnapshot:
        self._validate_now(now, monotonic_now)
        if self._failed:
            raise ValueError("failed aggregate-trade reconciliation cannot be resumed")
        if not isinstance(last_committed_trade, MarketAggregateTrade):
            raise TypeError("aggregate-trade recovery requires its last committed typed trade")
        if last_committed_trade.symbol != self.symbol:
            raise ValueError("aggregate-trade recovery anchor belongs to another symbol")
        if self._bootstrap_started:
            if self._last_reconciled_trade is None:
                raise ValueError("aggregate-trade bootstrap has no committed recovery anchor")
            if (
                self._last_reconciled_trade.normalized_content_identity
                != last_committed_trade.normalized_content_identity
            ):
                raise ValueError("aggregate-trade recovery anchor differs from the last commit")
        if any(aggregate_id < last_committed_trade.aggregate_id for aggregate_id in self._pending):
            self._fail(
                BinanceAggregateTradeReconciliationState.UNRECOVERABLE,
                "pending WebSocket aggregate predates the recovery anchor",
            )
            return self.snapshot(now=now, monotonic_now=monotonic_now)
        self._bootstrap_started = True
        self._anchor_trade = last_committed_trade
        self._cursor = last_committed_trade.aggregate_id
        self._last_reconciled_trade = last_committed_trade
        self._overlap_verified = False
        self._state = BinanceAggregateTradeReconciliationState.OBSERVED
        self._detail = "waiting for inclusive REST recovery overlap"
        return self.snapshot(
            now=now,
            monotonic_now=monotonic_now,
        )

    def observe_websocket(
        self,
        event: BinancePublicMarketEvent,
        *,
        now: DomainTime,
        monotonic_now: float,
    ) -> BinanceAggregateTradeReconciliationResult:
        self._validate_now(now, monotonic_now)
        if (
            not isinstance(event, BinancePublicMarketEvent)
            or event.kind is not MarketEventKind.AGGREGATE_TRADE
            or event.aggregate_trade is None
        ):
            raise ValueError("aggregate-trade reconciler accepts only aggregate stream events")
        trade = event.aggregate_trade
        if event.symbol != self.symbol or trade.symbol != self.symbol:
            raise ValueError("aggregate-trade WebSocket event belongs to another symbol")
        if self._failed:
            return self._result(now=now, monotonic_now=monotonic_now)
        self._expire_pending(now, monotonic_now)
        if self._failed:
            return self._result(now=now, monotonic_now=monotonic_now)
        if trade.received_time != event.received_time:
            self._fail(
                BinanceAggregateTradeReconciliationState.CONFLICT,
                "aggregate-trade receive time differs from its transport envelope",
            )
            return self._result(now=now, monotonic_now=monotonic_now)
        if not self._is_fresh(
            trade.trade_time,
            now,
            max_age=self.policy.max_aggregate_event_age_seconds,
        ):
            self._fail(
                BinanceAggregateTradeReconciliationState.STALE,
                "aggregate-trade WebSocket event is stale or future-dated",
            )
            return self._result(now=now, monotonic_now=monotonic_now)
        receive_age = (now.value - event.received_time.value).total_seconds()
        if (
            receive_age > self.policy.max_websocket_receive_age_seconds
            or receive_age < -self.policy.max_exchange_future_skew_seconds
        ):
            self._fail(
                BinanceAggregateTradeReconciliationState.STALE,
                "aggregate-trade WebSocket receive age is outside policy",
            )
            return self._result(now=now, monotonic_now=monotonic_now)
        if event.exchange_event_time_ms is None:
            self._fail(
                BinanceAggregateTradeReconciliationState.UNVERIFIED,
                "aggregate-trade WebSocket event has no exchange envelope time",
            )
            return self._result(now=now, monotonic_now=monotonic_now)
        exchange_event_time = _domain_time_from_millis(
            event.exchange_event_time_ms,
            name="E",
        )
        if (
            now.value - exchange_event_time.value
        ).total_seconds() < -self.policy.max_exchange_future_skew_seconds:
            self._fail(
                BinanceAggregateTradeReconciliationState.STALE,
                "aggregate-trade WebSocket envelope time is future-dated",
            )
            return self._result(now=now, monotonic_now=monotonic_now)

        aggregate_id = trade.aggregate_id
        rest_observation = self._rest_records.get(aggregate_id)
        if rest_observation is not None:
            if (
                rest_observation.aggregate_trade.normalized_content_identity
                != trade.normalized_content_identity
            ):
                self._fail(
                    BinanceAggregateTradeReconciliationState.CONFLICT,
                    f"aggregate trade {aggregate_id} differs between REST and WebSocket",
                )
            else:
                self._has_cross_source_match = True
            return self._result(now=now, monotonic_now=monotonic_now)

        pending = self._pending.get(aggregate_id)
        if pending is not None:
            if (
                pending.event.aggregate_trade is None
                or pending.event.aggregate_trade.normalized_content_identity
                != trade.normalized_content_identity
            ):
                self._fail(
                    BinanceAggregateTradeReconciliationState.CONFLICT,
                    f"aggregate trade {aggregate_id} has conflicting WebSocket observations",
                )
            return self._result(now=now, monotonic_now=monotonic_now)
        if self._cursor is not None and aggregate_id <= self._cursor:
            if len(self._pending) >= self.policy.max_pending_aggregate_events:
                self._fail(
                    BinanceAggregateTradeReconciliationState.UNVERIFIED,
                    "aggregate-trade WebSocket buffer exceeded its configured limit",
                )
                return self._result(now=now, monotonic_now=monotonic_now)
            self._pending[aggregate_id] = _PendingAggregateTrade(
                event=event,
                first_observed_monotonic=monotonic_now,
            )
            self._state = BinanceAggregateTradeReconciliationState.OBSERVED
            self._detail = "waiting for exact REST verification of delayed aggregate trade"
            return self._result(now=now, monotonic_now=monotonic_now)
        if len(self._pending) >= self.policy.max_pending_aggregate_events:
            self._fail(
                BinanceAggregateTradeReconciliationState.UNVERIFIED,
                "aggregate-trade WebSocket buffer exceeded its configured limit",
            )
            return self._result(now=now, monotonic_now=monotonic_now)
        self._pending[aggregate_id] = _PendingAggregateTrade(
            event=event,
            first_observed_monotonic=monotonic_now,
        )
        self._state = BinanceAggregateTradeReconciliationState.OBSERVED
        self._detail = "waiting for REST reconciliation of buffered aggregate trade"
        return self._result(now=now, monotonic_now=monotonic_now)

    def apply_rest_page(
        self,
        page: BinanceAggregateTradeRestPage,
        *,
        now: DomainTime,
        monotonic_now: float,
    ) -> BinanceAggregateTradeReconciliationResult:
        self._validate_now(now, monotonic_now)
        if not isinstance(page, BinanceAggregateTradeRestPage):
            raise TypeError("aggregate-trade reconciliation requires a typed REST page")
        if page.symbol != self.symbol:
            self._fail(
                BinanceAggregateTradeReconciliationState.CONFLICT,
                "aggregate-trade REST page belongs to another symbol",
            )
            return self._result(now=now, monotonic_now=monotonic_now)
        if self._failed:
            return self._result(now=now, monotonic_now=monotonic_now)
        self._expire_pending(now, monotonic_now)
        if self._failed:
            return self._result(now=now, monotonic_now=monotonic_now)
        if page.request_duration_seconds > self.policy.max_rest_response_duration_seconds:
            self._fail(
                BinanceAggregateTradeReconciliationState.STALE,
                "aggregate-trade REST response exceeded its configured duration",
            )
            return self._result(now=now, monotonic_now=monotonic_now)
        delayed_pending_floor = min(
            (
                aggregate_id
                for aggregate_id in self._pending
                if self._cursor is not None and aggregate_id <= self._cursor
            ),
            default=None,
        )
        delayed_recheck = (
            self._overlap_verified
            and delayed_pending_floor is not None
            and page.requested_from_id == delayed_pending_floor
        )
        if page.observations:
            newest_trade = page.observations[-1].aggregate_trade
            trade_age_seconds = (now.value - newest_trade.trade_time.value).total_seconds()
            if not self._is_fresh(
                newest_trade.trade_time,
                now,
                max_age=self.policy.max_rest_latest_trade_age_seconds,
            ) and not delayed_recheck:
                if (
                    self.policy.pause_on_quiet_source
                    and not self._bootstrap_started
                    # A latest-page request can predate the first WS trade.
                    # Do not anchor or release the old page. Keep the pending
                    # trade subject to the original age and overlap deadlines.
                    and (not self._pending or newest_trade.aggregate_id < min(self._pending))
                    and page.requested_from_id is None
                    and trade_age_seconds > self.policy.max_rest_latest_trade_age_seconds
                ):
                    self._waiting_for_fresh_bootstrap = True
                    self._detail = "waiting for a fresh REST bootstrap page"
                    return self._result(now=now, monotonic_now=monotonic_now)
                self._fail(
                    BinanceAggregateTradeReconciliationState.STALE,
                    "newest REST aggregate trade is stale or future-dated; "
                    f"aggregate_id={newest_trade.aggregate_id}; "
                    f"trade_time={newest_trade.trade_time.value.isoformat()}; "
                    f"response_received_at={page.response_received_at.value.isoformat()}; "
                    f"observed_at={now.value.isoformat()}; "
                    f"signed_age_seconds={trade_age_seconds:.6f}; "
                    f"maximum_age_seconds={self.policy.max_rest_latest_trade_age_seconds:.6f}; "
                    f"maximum_future_skew_seconds="
                    f"{self.policy.max_exchange_future_skew_seconds:.6f}; "
                    f"request_duration_seconds={page.request_duration_seconds:.6f}",
                )
                return self._result(now=now, monotonic_now=monotonic_now)

        if not self._bootstrap_started:
            if page.requested_from_id is not None:
                self._fail(
                    BinanceAggregateTradeReconciliationState.UNVERIFIED,
                    "aggregate-trade bootstrap must request the latest REST page",
                )
                return self._result(now=now, monotonic_now=monotonic_now)
            if not page.observations:
                self._fail(
                    BinanceAggregateTradeReconciliationState.UNVERIFIED,
                    "aggregate-trade bootstrap REST page is empty",
                )
                return self._result(now=now, monotonic_now=monotonic_now)
            if not self._validate_rest_page_observations(
                page,
                now=now,
                uncommitted=False,
            ):
                return self._result(now=now, monotonic_now=monotonic_now)
            self._bootstrap_started = True
            self._waiting_for_fresh_bootstrap = False
            self._anchor_trade = page.observations[-1].aggregate_trade
            self._cursor = self._anchor_trade.aggregate_id
            self._state = BinanceAggregateTradeReconciliationState.OBSERVED
            self._detail = "waiting for inclusive REST bootstrap overlap"
            for observation in page.observations:
                self._remember_rest_observation(
                    observation,
                    now=now,
                    uncommitted=False,
                )
                if self._failed:
                    break
            if not self._failed:
                for aggregate_id in self._pending:
                    if aggregate_id <= self._cursor and aggregate_id not in self._rest_records:
                        self._fail(
                            BinanceAggregateTradeReconciliationState.UNRECOVERABLE,
                            "buffered WebSocket aggregate predates the REST bootstrap page",
                        )
                        break
            return self._result(now=now, monotonic_now=monotonic_now)

        if not self._overlap_verified:
            return self._apply_anchor_overlap(
                page,
                now=now,
                monotonic_now=monotonic_now,
            )

        if delayed_recheck:
            if not self._validate_rest_page_observations(
                page,
                now=now,
                uncommitted=False,
            ):
                return self._result(now=now, monotonic_now=monotonic_now)
            page_ids = {observation.aggregate_trade.aggregate_id for observation in page.observations}
            if page.requested_from_id not in page_ids:
                self._fail(
                    BinanceAggregateTradeReconciliationState.UNRECOVERABLE,
                    "delayed WebSocket aggregate is absent from its exact-ID REST recheck",
                )
                return self._result(now=now, monotonic_now=monotonic_now)
            last_page_id = max(page_ids)
            for aggregate_id in tuple(self._pending):
                if (
                    aggregate_id <= self._cursor
                    and aggregate_id <= last_page_id
                    and aggregate_id not in page_ids
                ):
                    self._fail(
                        BinanceAggregateTradeReconciliationState.UNRECOVERABLE,
                        f"delayed WebSocket aggregate {aggregate_id} is absent from its REST recheck",
                    )
                    return self._result(now=now, monotonic_now=monotonic_now)
            for observation in page.observations:
                self._remember_rest_observation(
                    observation,
                    now=now,
                    uncommitted=False,
                )
                if self._failed:
                    break
            if not self._failed:
                if any(aggregate_id <= self._cursor for aggregate_id in self._pending):
                    self._detail = "waiting for exact REST verification of delayed aggregate trade"
                elif self._pending:
                    self._detail = "waiting for REST reconciliation of buffered aggregate trade"
                elif self._cursor is not None:
                    self._detail = (
                        f"REST-observed through aggregate trade {self._cursor}; "
                        "delayed WebSocket evidence rechecked"
                    )
            return self._result(now=now, monotonic_now=monotonic_now)

        expected_from_id = self._cursor + 1 if self._cursor is not None else None
        if page.requested_from_id != expected_from_id:
            self._fail(
                BinanceAggregateTradeReconciliationState.UNVERIFIED,
                "aggregate-trade REST page does not match the inclusive reconciliation cursor",
            )
            return self._result(now=now, monotonic_now=monotonic_now)
        if not self._validate_rest_page_observations(
            page,
            now=now,
            uncommitted=True,
        ):
            return self._result(now=now, monotonic_now=monotonic_now)
        for observation in page.observations:
            self._remember_rest_observation(
                observation,
                now=now,
                uncommitted=True,
            )
            if self._failed:
                break
        if self._failed:
            return self._result(now=now, monotonic_now=monotonic_now)
        newly_reconciled = self._release_reconciled_rows(now=now)
        return self._result(
            now=now,
            monotonic_now=monotonic_now,
            newly_reconciled=newly_reconciled,
        )

    def snapshot(
        self,
        *,
        now: DomainTime,
        monotonic_now: float,
    ) -> BinanceAggregateTradeReconciliationSnapshot:
        self._validate_now(now, monotonic_now)
        self._expire_pending(now, monotonic_now)
        quiet = self._waiting_for_fresh_bootstrap
        quiet_detail = self._detail
        if not self._failed and self._last_reconciled_trade is not None:
            trade_age_seconds = (
                now.value - self._last_reconciled_trade.trade_time.value
            ).total_seconds()
            if not self._is_fresh(
                self._last_reconciled_trade.trade_time,
                now,
                max_age=self.policy.max_last_reconciled_aggregate_age_seconds,
            ):
                detail = (
                    "last reconciled aggregate trade is stale or future-dated; "
                    f"aggregate_id={self._last_reconciled_trade.aggregate_id}; "
                    f"trade_time={self._last_reconciled_trade.trade_time.value.isoformat()}; "
                    f"observed_at={now.value.isoformat()}; "
                    f"signed_age_seconds={trade_age_seconds:.6f}; "
                    f"pending_websocket_aggregates={len(self._pending)}; "
                    "maximum_age_seconds="
                    f"{self.policy.max_last_reconciled_aggregate_age_seconds:.6f}; "
                    f"maximum_future_skew_seconds="
                    f"{self.policy.max_exchange_future_skew_seconds:.6f}"
                )
                if (
                    self.policy.pause_on_quiet_source
                    and self._overlap_verified
                    and trade_age_seconds > self.policy.max_last_reconciled_aggregate_age_seconds
                ):
                    quiet = True
                    quiet_detail = detail
                else:
                    self._fail(BinanceAggregateTradeReconciliationState.STALE, detail)
        if self._failed:
            state = self._state
        elif quiet:
            state = BinanceAggregateTradeReconciliationState.QUIET
        elif self._pending or not self._overlap_verified:
            state = BinanceAggregateTradeReconciliationState.OBSERVED
        elif self._has_cross_source_match:
            state = BinanceAggregateTradeReconciliationState.CROSS_SOURCE_MATCHED
        else:
            state = BinanceAggregateTradeReconciliationState.OBSERVED
        ready = (
            not self._failed
            and not quiet
            and self._overlap_verified
            and not self._pending
            and self._last_reconciled_trade is not None
        )
        return BinanceAggregateTradeReconciliationSnapshot(
            schema_version="binance-aggregate-trade-reconciliation/v1",
            reconciliation_identity=self.reconciliation_identity,
            policy_identity=self.policy.identity,
            state=state,
            locally_ready=ready,
            cursor=self._cursor,
            next_from_id=self.next_from_id,
            pending_aggregate_ids=tuple(sorted(self._pending)),
            last_reconciled_aggregate_id=(
                self._last_reconciled_trade.aggregate_id
                if self._last_reconciled_trade is not None
                else None
            ),
            last_reconciled_trade_time=(
                self._last_reconciled_trade.trade_time
                if self._last_reconciled_trade is not None
                else None
            ),
            detail=quiet_detail if quiet and not self._failed else self._detail,
        )

    def _apply_anchor_overlap(
        self,
        page: BinanceAggregateTradeRestPage,
        *,
        now: DomainTime,
        monotonic_now: float,
    ) -> BinanceAggregateTradeReconciliationResult:
        anchor = self._anchor_trade
        if anchor is None or page.requested_from_id != anchor.aggregate_id:
            self._fail(
                BinanceAggregateTradeReconciliationState.UNVERIFIED,
                "aggregate-trade REST overlap did not use the anchor fromId",
            )
            return self._result(now=now, monotonic_now=monotonic_now)
        if not page.observations or (
            page.observations[0].aggregate_trade.aggregate_id != anchor.aggregate_id
        ):
            self._fail(
                BinanceAggregateTradeReconciliationState.UNRECOVERABLE,
                "inclusive aggregate-trade REST overlap is unavailable",
            )
            return self._result(now=now, monotonic_now=monotonic_now)
        overlap = page.observations[0]
        if (
            overlap.aggregate_trade.normalized_content_identity
            != anchor.normalized_content_identity
        ):
            self._fail(
                BinanceAggregateTradeReconciliationState.CONFLICT,
                "inclusive aggregate-trade REST overlap contradicts its anchor",
            )
            return self._result(now=now, monotonic_now=monotonic_now)
        if not self._validate_rest_page_observations(
            page,
            now=now,
            uncommitted=True,
        ):
            return self._result(now=now, monotonic_now=monotonic_now)

        self._overlap_verified = True
        self._last_reconciled_trade = anchor
        self._detail = "inclusive REST overlap verified"
        for position, observation in enumerate(page.observations):
            self._remember_rest_observation(
                observation,
                now=now,
                uncommitted=position > 0,
            )
            if self._failed:
                break
        newly_reconciled = self._release_reconciled_rows(now=now)
        return self._result(
            now=now,
            monotonic_now=monotonic_now,
            newly_reconciled=newly_reconciled,
        )

    def _validate_rest_page_observations(
        self,
        page: BinanceAggregateTradeRestPage,
        *,
        now: DomainTime,
        uncommitted: bool,
    ) -> bool:
        page_trades: dict[int, MarketAggregateTrade] = {}
        additional_uncommitted: set[int] = set()
        for observation in page.observations:
            trade = observation.aggregate_trade
            aggregate_id = trade.aggregate_id
            if trade.symbol != self.symbol:
                self._fail(
                    BinanceAggregateTradeReconciliationState.CONFLICT,
                    f"REST aggregate trade {aggregate_id} belongs to another symbol",
                )
                return False
            if (
                observation.request_identity != page.request_identity
                or observation.page_identity != page.page_identity
                or observation.endpoint != page.endpoint
                or observation.requested_from_id != page.requested_from_id
                or observation.limit != page.limit
                or observation.request_started_at != page.request_started_at
                or observation.response_received_at != page.response_received_at
                or observation.request_duration_seconds != page.request_duration_seconds
            ):
                self._fail(
                    BinanceAggregateTradeReconciliationState.UNVERIFIED,
                    "aggregate-trade REST row provenance does not match its page",
                )
                return False

            repeated = page_trades.get(aggregate_id)
            if (
                repeated is not None
                and repeated.normalized_content_identity != trade.normalized_content_identity
            ):
                self._fail(
                    BinanceAggregateTradeReconciliationState.CONFLICT,
                    f"aggregate trade {aggregate_id} conflicts within the REST page",
                )
                return False
            page_trades[aggregate_id] = trade

            existing = self._rest_records.get(aggregate_id)
            if (
                existing is not None
                and existing.aggregate_trade.normalized_content_identity
                != trade.normalized_content_identity
            ):
                self._fail(
                    BinanceAggregateTradeReconciliationState.CONFLICT,
                    f"aggregate trade {aggregate_id} has conflicting REST observations",
                )
                return False
            pending = self._pending.get(aggregate_id)
            pending_trade = pending.event.aggregate_trade if pending is not None else None
            if pending is not None and (
                pending_trade is None
                or pending_trade.normalized_content_identity != trade.normalized_content_identity
            ):
                self._fail(
                    BinanceAggregateTradeReconciliationState.CONFLICT,
                    f"aggregate trade {aggregate_id} differs between REST and WebSocket",
                )
                return False

            if uncommitted and self._cursor is not None and aggregate_id > self._cursor:
                if not self._is_fresh(
                    trade.trade_time,
                    now,
                    max_age=self.policy.max_aggregate_event_age_seconds,
                ):
                    self._fail(
                        BinanceAggregateTradeReconciliationState.STALE,
                        f"aggregate trade {aggregate_id} arrived outside its event-age policy",
                    )
                    return False
                if aggregate_id not in self._uncommitted_rest:
                    additional_uncommitted.add(aggregate_id)

        if (
            len(self._uncommitted_rest) + len(additional_uncommitted)
            > BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE
        ):
            self._fail(
                BinanceAggregateTradeReconciliationState.UNVERIFIED,
                "uncommitted REST aggregate buffer exceeded its fixed page bound",
            )
            return False
        return True

    def _remember_rest_observation(
        self,
        observation: BinanceAggregateTradeRestObservation,
        *,
        now: DomainTime,
        uncommitted: bool,
    ) -> None:
        trade = observation.aggregate_trade
        aggregate_id = trade.aggregate_id
        existing = self._rest_records.get(aggregate_id)
        if existing is not None:
            if (
                existing.aggregate_trade.normalized_content_identity
                != trade.normalized_content_identity
            ):
                self._fail(
                    BinanceAggregateTradeReconciliationState.CONFLICT,
                    f"aggregate trade {aggregate_id} has conflicting REST observations",
                )
                return
        else:
            self._rest_records[aggregate_id] = observation
        pending = self._pending.get(aggregate_id)
        if pending is not None:
            pending_trade = pending.event.aggregate_trade
            if (
                pending_trade is None
                or pending_trade.normalized_content_identity != trade.normalized_content_identity
            ):
                self._fail(
                    BinanceAggregateTradeReconciliationState.CONFLICT,
                    f"aggregate trade {aggregate_id} differs between REST and WebSocket",
                )
                return
            del self._pending[aggregate_id]
            self._has_cross_source_match = True
        if uncommitted and self._cursor is not None and aggregate_id > self._cursor:
            if (
                aggregate_id not in self._uncommitted_rest
                and len(self._uncommitted_rest) >= BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE
            ):
                self._fail(
                    BinanceAggregateTradeReconciliationState.UNVERIFIED,
                    "uncommitted REST aggregate buffer exceeded its fixed page bound",
                )
                return
            self._uncommitted_rest[aggregate_id] = observation
        self._trim_rest_records()

    def _release_reconciled_rows(
        self,
        *,
        now: DomainTime,
    ) -> tuple[BinanceAggregateTradeRestObservation, ...]:
        if self._failed:
            return ()
        pending_floor = min(self._pending) if self._pending else None
        newly_reconciled: list[BinanceAggregateTradeRestObservation] = []
        for aggregate_id in sorted(tuple(self._uncommitted_rest)):
            if pending_floor is not None and aggregate_id >= pending_floor:
                break
            observation = self._uncommitted_rest[aggregate_id]
            trade = observation.aggregate_trade
            if not self._is_fresh(
                trade.trade_time,
                now,
                max_age=self.policy.max_aggregate_event_age_seconds,
            ):
                self._fail(
                    BinanceAggregateTradeReconciliationState.STALE,
                    f"aggregate trade {aggregate_id} arrived outside its event-age policy",
                )
                return ()
            if self._cursor is not None and aggregate_id <= self._cursor:
                del self._uncommitted_rest[aggregate_id]
                continue
            self._cursor = aggregate_id
            self._last_reconciled_trade = trade
            newly_reconciled.append(observation)
            del self._uncommitted_rest[aggregate_id]
        if self._pending:
            self._detail = "waiting for REST reconciliation of buffered aggregate trade"
        elif self._last_reconciled_trade is not None:
            self._detail = (
                f"REST-observed through aggregate trade {self._last_reconciled_trade.aggregate_id}"
            )
        return tuple(newly_reconciled)

    def _trim_rest_records(self) -> None:
        retained_record_limit = BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE + 1
        while len(self._rest_records) > retained_record_limit:
            removable = next(
                (
                    aggregate_id
                    for aggregate_id in self._rest_records
                    if aggregate_id != self._cursor
                    and aggregate_id not in self._pending
                    and aggregate_id not in self._uncommitted_rest
                ),
                None,
            )
            if removable is None:
                self._fail(
                    BinanceAggregateTradeReconciliationState.UNVERIFIED,
                    "retained REST aggregate evidence exceeded its fixed bound",
                )
                return
            del self._rest_records[removable]

    def _is_fresh(
        self,
        event_time: DomainTime,
        now: DomainTime,
        *,
        max_age: float,
    ) -> bool:
        age_seconds = (now.value - event_time.value).total_seconds()
        return (
            age_seconds <= max_age and age_seconds >= -self.policy.max_exchange_future_skew_seconds
        )

    def _expire_pending(self, now: DomainTime, monotonic_now: float) -> None:
        if self._failed or not self._pending:
            return
        for aggregate_id, pending in self._pending.items():
            trade = pending.event.aggregate_trade
            if trade is None:
                self._fail(
                    BinanceAggregateTradeReconciliationState.UNVERIFIED,
                    f"pending aggregate trade {aggregate_id} lost its typed fact",
                )
                return
            receive_age = (now.value - pending.event.received_time.value).total_seconds()
            if (
                not self._is_fresh(
                    trade.trade_time,
                    now,
                    max_age=self.policy.max_aggregate_event_age_seconds,
                )
                or receive_age > self.policy.max_websocket_receive_age_seconds
                or receive_age < -self.policy.max_exchange_future_skew_seconds
            ):
                self._fail(
                    BinanceAggregateTradeReconciliationState.STALE,
                    f"pending aggregate trade {aggregate_id} exceeded source-age policy",
                )
                return
        oldest = min(pending.first_observed_monotonic for pending in self._pending.values())
        if monotonic_now < oldest:
            self._fail(
                BinanceAggregateTradeReconciliationState.UNVERIFIED,
                "aggregate-trade monotonic observation time regressed",
            )
        elif monotonic_now - oldest >= self.policy.reconciliation_deadline_seconds:
            self._fail(
                BinanceAggregateTradeReconciliationState.UNVERIFIED,
                "WebSocket aggregate trade was not reconciled before its deadline",
            )

    def _fail(
        self,
        state: BinanceAggregateTradeReconciliationState,
        detail: str,
    ) -> None:
        if not self._failed:
            self._failed = True
            self._state = state
            self._detail = detail

    def _result(
        self,
        *,
        now: DomainTime,
        monotonic_now: float,
        newly_reconciled: tuple[BinanceAggregateTradeRestObservation, ...] = (),
    ) -> BinanceAggregateTradeReconciliationResult:
        return BinanceAggregateTradeReconciliationResult(
            snapshot=self.snapshot(now=now, monotonic_now=monotonic_now),
            newly_reconciled=newly_reconciled,
        )

    @staticmethod
    def _validate_monotonic_now(monotonic_now: float) -> None:
        if (
            isinstance(monotonic_now, bool)
            or not isinstance(monotonic_now, (int, float))
            or not math.isfinite(monotonic_now)
        ):
            raise ValueError("monotonic_now must be a finite number")

    def _validate_now(self, now: DomainTime, monotonic_now: float) -> None:
        if not isinstance(now, DomainTime):
            raise TypeError("aggregate-trade reconciliation time must be a domain time")
        self._validate_monotonic_now(monotonic_now)


class BinanceAggregateTradeRestPollDisposition(str, Enum):
    POLLED = "POLLED"
    INTERVAL_NOT_ELAPSED = "INTERVAL_NOT_ELAPSED"
    WEIGHT_BUDGET_EXHAUSTED = "WEIGHT_BUDGET_EXHAUSTED"


@dataclass(frozen=True, slots=True)
class BinanceAggregateTradeRestPollOutcome:
    disposition: BinanceAggregateTradeRestPollDisposition
    next_eligible_monotonic: float
    rest_page: BinanceAggregateTradeRestPage | None
    reconciliation: BinanceAggregateTradeReconciliationResult | None
    schema_version: str = field(
        default="binance-aggregate-trade-rest-poll-outcome/v1",
        init=False,
    )

    def __post_init__(self) -> None:
        if self.schema_version != "binance-aggregate-trade-rest-poll-outcome/v1":
            raise ValueError("invalid aggregate-trade REST poll outcome schema")
        if not isinstance(self.disposition, BinanceAggregateTradeRestPollDisposition):
            raise TypeError("aggregate-trade REST poll disposition is invalid")
        if (
            isinstance(self.next_eligible_monotonic, bool)
            or not isinstance(self.next_eligible_monotonic, (int, float))
            or not math.isfinite(self.next_eligible_monotonic)
        ):
            raise ValueError("next eligible poll time must be finite")
        if (self.rest_page is None) != (self.reconciliation is None):
            raise ValueError("REST page and reconciliation evidence must be paired")
        completed = self.disposition is BinanceAggregateTradeRestPollDisposition.POLLED
        if completed != (self.rest_page is not None):
            raise ValueError("only a completed REST poll carries page and reconciliation evidence")
        if self.rest_page is not None and not isinstance(
            self.rest_page,
            BinanceAggregateTradeRestPage,
        ):
            raise TypeError("aggregate-trade REST poll page is invalid")


@dataclass(frozen=True, slots=True)
class _BinanceAggregateTradeRestRequest:
    disposition: BinanceAggregateTradeRestPollDisposition
    next_eligible_monotonic: float
    rest_page: BinanceAggregateTradeRestPage | None = None
    response_monotonic: float | None = None


class BinanceAggregateTradeRestPoller:
    def __init__(
        self,
        *,
        reconciler: BinanceAggregateTradeReconciler,
        transport: BinancePublicAggregateTradesRestTransport,
        max_response_bytes: int,
        wall_clock: Callable[[], DomainTime] | None = None,
        monotonic_clock: Callable[[], float] | None = None,
        market_data_environment: BinancePublicMarketDataEnvironment = (
            BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC
        ),
    ) -> None:
        if not isinstance(reconciler, BinanceAggregateTradeReconciler):
            raise TypeError("aggregate-trade REST poller requires its reconciler")
        if type(max_response_bytes) is not int or max_response_bytes <= 0:
            raise ValueError("aggregate-trade REST response byte limit must be positive")
        self.reconciler = reconciler
        self.transport = transport
        self.max_response_bytes = max_response_bytes
        self._market_data_environment = market_data_environment
        self._wall_clock = wall_clock or _utc_now
        self._monotonic = monotonic_clock or time.monotonic
        self._last_request_started_monotonic: float | None = None
        self._request_weights: deque[tuple[float, int]] = deque()
        self._rate_limit_error: BinancePublicTransportError | None = None

    def request_once(
        self,
        *,
        from_id: int | None,
    ) -> _BinanceAggregateTradeRestRequest:
        if self._rate_limit_error is not None:
            raise self._rate_limit_error
        if from_id is not None and (type(from_id) is not int or from_id < 0):
            raise ValueError("aggregate-trade REST fromId must be a non-negative integer")
        monotonic_now = self._monotonic()
        BinanceAggregateTradeReconciler._validate_monotonic_now(monotonic_now)
        if (
            self._last_request_started_monotonic is not None
            and monotonic_now < self._last_request_started_monotonic
        ):
            raise ValueError("aggregate-trade REST poll monotonic clock regressed")
        self._expire_weight_window(monotonic_now)
        weight_used = sum(weight for _, weight in self._request_weights)
        interval_at = (
            self._last_request_started_monotonic + self.reconciler.policy.rest_poll_interval_seconds
            if self._last_request_started_monotonic is not None
            else monotonic_now
        )
        if (
            weight_used + BINANCE_AGGREGATE_TRADES_REQUEST_WEIGHT
            > self.reconciler.policy.rest_weight_budget_per_minute
        ):
            return _BinanceAggregateTradeRestRequest(
                disposition=BinanceAggregateTradeRestPollDisposition.WEIGHT_BUDGET_EXHAUSTED,
                next_eligible_monotonic=self._next_eligible_monotonic(
                    monotonic_now,
                    interval_at=interval_at,
                    weight_used=weight_used,
                ),
            )
        if monotonic_now < interval_at:
            return _BinanceAggregateTradeRestRequest(
                disposition=BinanceAggregateTradeRestPollDisposition.INTERVAL_NOT_ELAPSED,
                next_eligible_monotonic=interval_at,
            )

        request_started_at = self._wall_clock()
        self._last_request_started_monotonic = monotonic_now
        self._request_weights.append((monotonic_now, BINANCE_AGGREGATE_TRADES_REQUEST_WEIGHT))
        try:
            response = self.transport.get_aggregate_trades(
                symbol=self.reconciler.symbol,
                from_id=from_id,
                limit=BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE,
                timeout_seconds=self.reconciler.policy.max_rest_response_duration_seconds,
                max_response_bytes=self.max_response_bytes,
            )
        except BinancePublicTransportError as exc:
            self._retain_rate_limit_error(exc)
            raise
        response_monotonic = self._monotonic()
        BinanceAggregateTradeReconciler._validate_monotonic_now(response_monotonic)
        if response_monotonic < monotonic_now:
            raise ValueError("aggregate-trade REST response monotonic time regressed")
        response_received_at = self._wall_clock()
        try:
            page = parse_binance_aggregate_trade_rest_page(
                response,
                symbol=self.reconciler.symbol,
                requested_from_id=from_id,
                limit=BINANCE_AGGREGATE_TRADES_MAX_PAGE_SIZE,
                request_started_at=request_started_at,
                response_received_at=response_received_at,
                request_duration_seconds=response_monotonic - monotonic_now,
                max_response_bytes=self.max_response_bytes,
                market_data_environment=self._market_data_environment,
            )
        except BinancePublicTransportError as exc:
            self._retain_rate_limit_error(exc)
            raise
        self._expire_weight_window(response_monotonic)
        response_weight_used = sum(weight for _, weight in self._request_weights)
        next_interval_at = monotonic_now + self.reconciler.policy.rest_poll_interval_seconds
        return _BinanceAggregateTradeRestRequest(
            disposition=BinanceAggregateTradeRestPollDisposition.POLLED,
            next_eligible_monotonic=self._next_eligible_monotonic(
                response_monotonic,
                interval_at=next_interval_at,
                weight_used=response_weight_used,
            ),
            rest_page=page,
            response_monotonic=response_monotonic,
        )

    def apply_request(
        self,
        request: _BinanceAggregateTradeRestRequest,
    ) -> BinanceAggregateTradeRestPollOutcome:
        if not isinstance(request, _BinanceAggregateTradeRestRequest):
            raise TypeError("aggregate-trade REST poller requires its fetched request result")
        if request.rest_page is None:
            return BinanceAggregateTradeRestPollOutcome(
                disposition=request.disposition,
                next_eligible_monotonic=request.next_eligible_monotonic,
                rest_page=None,
                reconciliation=None,
            )
        if request.response_monotonic is None:
            raise ValueError("aggregate-trade REST response has no monotonic completion time")
        reconciliation = self.reconciler.apply_rest_page(
            request.rest_page,
            now=request.rest_page.response_received_at,
            monotonic_now=request.response_monotonic,
        )
        return BinanceAggregateTradeRestPollOutcome(
            disposition=request.disposition,
            next_eligible_monotonic=request.next_eligible_monotonic,
            rest_page=request.rest_page,
            reconciliation=reconciliation,
        )

    def poll_once(self) -> BinanceAggregateTradeRestPollOutcome:
        request = self.request_once(from_id=self.reconciler.next_from_id)
        return self.apply_request(request)

    def _expire_weight_window(self, monotonic_now: float) -> None:
        while (
            self._request_weights
            and monotonic_now - self._request_weights[0][0] >= BINANCE_REST_WEIGHT_WINDOW_SECONDS
        ):
            self._request_weights.popleft()

    def _retain_rate_limit_error(self, error: BinancePublicTransportError) -> None:
        if error.status_code in {418, 429} and self._rate_limit_error is None:
            self._rate_limit_error = error

    def _next_eligible_monotonic(
        self,
        monotonic_now: float,
        *,
        interval_at: float,
        weight_used: int,
    ) -> float:
        weight_at = monotonic_now
        if (
            weight_used + BINANCE_AGGREGATE_TRADES_REQUEST_WEIGHT
            > self.reconciler.policy.rest_weight_budget_per_minute
        ):
            remaining_weight = weight_used
            for request_time, request_weight in self._request_weights:
                remaining_weight -= request_weight
                if (
                    remaining_weight + BINANCE_AGGREGATE_TRADES_REQUEST_WEIGHT
                    <= self.reconciler.policy.rest_weight_budget_per_minute
                ):
                    weight_at = request_time + BINANCE_REST_WEIGHT_WINDOW_SECONDS
                    break
        return max(interval_at, weight_at)


class _BinanceGenerationObservationPipeline:
    def __init__(
        self,
        *,
        generation: MarketDataGeneration,
        config: BinancePublicMarketDataConfig,
        rest_transport: BinancePublicAggregateTradesRestTransport,
        rest_executor: ThreadPoolExecutor,
        wall_clock: Callable[[], DomainTime],
        monotonic_clock: Callable[[], float],
        depth_rest_transport: BinancePublicDepthRestTransport | None = None,
        stop_event: threading.Event | None = None,
        diagnostic_observer: Callable[[Mapping[str, int | str]], None] | None = None,
        bootstrap_observer: Callable[[BinanceAggregateTradeObservationRecord], None] | None = None,
        page_observer: Callable[[str, BinanceAggregateTradeRestPage], None] | None = None,
    ) -> None:
        policy = config.aggregate_trade_reconciliation_policy
        if policy is None:
            raise ValueError("market-data observation pipeline requires an explicit policy")
        self.generation = generation
        self.config = config
        self.policy = policy
        self._wall_clock = wall_clock
        self._monotonic = monotonic_clock
        self._rest_executor = rest_executor
        self._depth_rest_transport = depth_rest_transport
        self._stop_event = stop_event
        self._diagnostic_observer = diagnostic_observer
        self._bootstrap_observer = bootstrap_observer
        self._page_observer = page_observer
        self._reconciler = BinanceAggregateTradeReconciler(
            symbol=config.symbol,
            policy=policy,
        )
        self._poller = BinanceAggregateTradeRestPoller(
            reconciler=self._reconciler,
            transport=rest_transport,
            max_response_bytes=config.max_aggregate_trade_response_bytes,
            wall_clock=wall_clock,
            monotonic_clock=monotonic_clock,
            market_data_environment=config.market_data_environment,
        )
        self._depth_book = BinanceDepthDerivedBBOBook(
            policy=policy,
            max_dedupe_entries=config.max_dedupe_entries,
        )
        self._depth_snapshot_recoveries = 0
        self._pending_depth_snapshot: BinanceDepthSnapshotRecord | None = None
        self._pending_depth_snapshot_since: float | None = None
        self._rest_future: Future[_BinanceAggregateTradeRestRequest] | None = None
        self._pending_reconciled_records: deque[BinanceAggregateTradeObservationRecord] = deque()
        self._next_poll_monotonic = monotonic_clock()
        self._rest_page_attempted = False
        self._aggregate_event_observed = False
        self._failure: BinanceConnectorIncident | None = None
        self._failure_emitted = False
        self._quiet = False
        self._quiet_notice: BinanceConnectorIncident | None = None
        self._finished = False

    @property
    def failed(self) -> bool:
        return self._failure is not None

    @property
    def failure_incident(self) -> BinanceConnectorIncident | None:
        return self._failure

    def tick(
        self,
        *,
        check_depth_freshness: bool = True,
        drain_reconciled: bool = True,
    ) -> tuple[BinanceConnectorRecord, ...]:
        # A quiet notice queued by the previous frame predates any trade
        # released by this tick. Deliver it before the recovery evidence.
        records: list[BinanceConnectorRecord] = []
        if self._quiet_notice is not None:
            records.append(self._quiet_notice)
            self._quiet_notice = None
        if (
            self._pending_depth_snapshot is not None
            and self._pending_depth_snapshot_since is not None
            and self._monotonic() - self._pending_depth_snapshot_since
            > self.config.depth_bridge_timeout_seconds
        ):
            records.extend(
                self._fail_pending_depth_snapshot(
                    "DEPTH_RESNAPSHOT_BRIDGE_TIMEOUT",
                    "fresh depth snapshot was not bridged before the bounded deadline",
                )
            )
        completed_records = self._complete_rest_request(wait=False)
        records.extend(self._stage_reconciled_records(completed_records))
        if self._failure is None:
            self._check_aggregate_freshness()
            if check_depth_freshness:
                self._check_depth_freshness()
        if self._failure is not None:
            self._pending_reconciled_records.clear()
            retained = tuple(
                record
                for record in records
                if (
                    isinstance(record, BinanceConnectorIncident) and record.fatal
                )
                or (
                    isinstance(record, BinanceDepthSnapshotRecord)
                    and record.bridge_status is DepthDecision.FAIL
                )
            )
            return retained or self._take_failure()
        if drain_reconciled:
            records.extend(
                self._drain_reconciled_records(_AGGREGATE_RECONCILIATION_EMIT_SLICE_SIZE)
            )
        if (
            not self._finished
            and self._rest_future is None
            and not self._pending_reconciled_records
            and self._monotonic() >= self._next_poll_monotonic
        ):
            self._rest_future = self._rest_executor.submit(
                self._poller.request_once,
                from_id=self._reconciler.next_from_id,
            )
        records.extend(self._take_failure())
        if self._quiet_notice is not None:
            records.append(self._quiet_notice)
            self._quiet_notice = None
        return tuple(records)

    def install_depth_snapshot(
        self,
        record: BinanceDepthSnapshotRecord,
    ) -> tuple[BinanceConnectorRecord, ...]:
        if self._failure is not None:
            return self._take_failure()
        if record.generation_identity != self.generation.source_identity:
            self._fail(
                "DEPTH_SNAPSHOT_GENERATION_MISMATCH",
                "depth snapshot belongs to another transport generation",
            )
        else:
            outcome = self._depth_book.install_snapshot(
                record,
                now=self._wall_clock(),
            )
            if outcome.state is BinanceDepthDerivedBBOState.INVALIDATED:
                self._fail(
                    "DEPTH_DERIVED_BBO_SNAPSHOT_INVALID",
                    outcome.detail or "depth snapshot did not initialize a valid book",
                )
        return self._take_failure()

    def observe_event(
        self,
        event: BinancePublicMarketEvent,
        *,
        received_monotonic: float,
    ) -> tuple[BinanceConnectorRecord, ...]:
        if self._failure is not None:
            return self._take_failure()
        if event.kind is MarketEventKind.AGGREGATE_TRADE:
            self._aggregate_event_observed = True
            try:
                result = self._reconciler.observe_websocket(
                    event,
                    now=self._wall_clock(),
                    monotonic_now=received_monotonic,
                )
            except ValueError as exc:
                self._fail(
                    "AGGREGATE_WEBSOCKET_INVALID",
                    str(exc),
                    event_identity=event.source_event_key,
                )
            else:
                self._check_aggregate_snapshot(result.snapshot, event.source_event_key)
        elif event.kind is MarketEventKind.DEPTH_DIFF:
            try:
                outcome = self._depth_book.apply_diff(
                    event,
                    now=self._wall_clock(),
                )
            except ValueError as exc:
                self._fail(
                    "DEPTH_DERIVED_BBO_INVALID",
                    str(exc),
                    event_identity=event.source_event_key,
                )
            else:
                if outcome.state is BinanceDepthDerivedBBOState.INVALIDATED:
                    diagnostic = self._depth_book.last_invalidation_diagnostic
                    if diagnostic is not None:
                        _emit_market_diagnostic(
                            self._diagnostic_observer,
                            "depth_book_invalidated",
                            reason=outcome.detail or "depth book invalidated",
                            **diagnostic,
                        )
                    recovery_records = self._recover_depth_snapshot(event, outcome.detail)
                    if recovery_records is not None:
                        return recovery_records
                    self._fail(
                        "DEPTH_DERIVED_BBO_INVALID",
                        outcome.detail or "depth book invalidated",
                        event_identity=event.source_event_key,
                    )
                elif outcome.snapshot_covered:
                    return ()
                elif outcome.observation is not None:
                    records: list[BinanceConnectorRecord] = []
                    if self._pending_depth_snapshot is not None:
                        records.append(
                            replace(
                                self._pending_depth_snapshot,
                                bridge_status=DepthDecision.ACCEPT,
                            )
                        )
                        self._pending_depth_snapshot = None
                        self._pending_depth_snapshot_since = None
                    records.append(BinanceDepthDerivedBBOObservationRecord(
                            generation=self.generation,
                            policy_identity=self.policy.identity,
                            source_event=event,
                            observation=outcome.observation,
                        ))
                    return tuple(records)
        return self._take_failure()

    def _recover_depth_snapshot(
        self,
        event: BinancePublicMarketEvent,
        invalidation_detail: str | None,
    ) -> tuple[BinanceConnectorRecord, ...] | None:
        recoverable = invalidation_detail in {
            "depth diff exhausted known levels on one side",
            "depth-derived best quote exceeds initial snapshot coverage",
        }
        if not recoverable or self.config.max_depth_snapshot_recoveries == 0:
            return None
        if self._depth_rest_transport is None:
            self._fail(
                "DEPTH_RESNAPSHOT_UNAVAILABLE",
                "no depth REST transport is configured for bounded recovery",
                event_identity=event.source_event_key,
            )
            self._emit_depth_resnapshot_failure(
                "DEPTH_RESNAPSHOT_UNAVAILABLE", event.source_event_key
            )
            return self._take_failure()
        if self._depth_snapshot_recoveries >= self.config.max_depth_snapshot_recoveries:
            self._fail(
                "DEPTH_RESNAPSHOT_RETRY_EXHAUSTED",
                "bounded depth snapshot recovery attempts were exhausted",
                event_identity=event.source_event_key,
            )
            self._emit_depth_resnapshot_failure(
                "DEPTH_RESNAPSHOT_RETRY_EXHAUSTED", event.source_event_key
            )
            return self._take_failure()
        if self._stop_event is not None and self._stop_event.is_set():
            self._fail(
                "DEPTH_RESNAPSHOT_STOP_REQUESTED",
                "operator stop arrived before the bounded depth snapshot recovery",
                event_identity=event.source_event_key,
            )
            self._emit_depth_resnapshot_failure(
                "DEPTH_RESNAPSHOT_STOP_REQUESTED", event.source_event_key
            )
            return self._take_failure()

        self._depth_snapshot_recoveries += 1
        attempt = self._depth_snapshot_recoveries
        started = self._monotonic()
        _emit_market_diagnostic(
            self._diagnostic_observer,
            "depth_resnapshot_started",
            generation_identity=self.generation.source_identity,
            attempt=attempt,
            attempt_limit=self.config.max_depth_snapshot_recoveries,
            diff_final_update_id=(event.depth_update_range[1] if event.depth_update_range else 0),
        )
        try:
            response = self._depth_rest_transport.get_depth_snapshot(
                symbol=self.config.symbol,
                limit=self.config.depth_snapshot_limit,
                timeout_seconds=self.config.connection_timeout_seconds,
                max_response_bytes=self.config.max_snapshot_bytes,
            )
            request_duration = self._monotonic() - started
            if request_duration > self.config.connection_timeout_seconds:
                raise TimeoutError("depth snapshot recovery exceeded its request deadline")
            snapshot = parse_binance_depth_snapshot(
                response,
                symbol=self.config.symbol,
                limit=self.config.depth_snapshot_limit,
                max_response_bytes=self.config.max_snapshot_bytes,
                received_time=self._wall_clock(),
            )
        except BinancePublicTransportError as exc:
            if exc.status_code == 418:
                kind = "DEPTH_RESNAPSHOT_BAN"
            elif exc.status_code == 429:
                kind = "DEPTH_RESNAPSHOT_RATE_LIMIT"
            else:
                kind = "DEPTH_RESNAPSHOT_TRANSPORT_ERROR"
            self._fail(kind, str(exc), event_identity=event.source_event_key)
            self._emit_depth_resnapshot_failure(kind, event.source_event_key)
            return self._take_failure()
        except TimeoutError as exc:
            self._fail(
                "DEPTH_RESNAPSHOT_TIMEOUT",
                str(exc),
                event_identity=event.source_event_key,
            )
            self._emit_depth_resnapshot_failure(
                "DEPTH_RESNAPSHOT_TIMEOUT", event.source_event_key
            )
            return self._take_failure()
        except BinancePublicProtocolError as exc:
            self._fail(
                "DEPTH_RESNAPSHOT_INVALID",
                str(exc),
                event_identity=event.source_event_key,
            )
            self._emit_depth_resnapshot_failure(
                "DEPTH_RESNAPSHOT_INVALID", event.source_event_key
            )
            return self._take_failure()
        except Exception as exc:
            self._fail(
                "DEPTH_RESNAPSHOT_TRANSPORT_ERROR",
                f"depth snapshot recovery raised {type(exc).__name__}",
                event_identity=event.source_event_key,
            )
            self._emit_depth_resnapshot_failure(
                "DEPTH_RESNAPSHOT_TRANSPORT_ERROR", event.source_event_key
            )
            return self._take_failure()

        if self._stop_event is not None and self._stop_event.is_set():
            self._fail(
                "DEPTH_RESNAPSHOT_STOP_REQUESTED",
                "operator stop arrived while the bounded depth snapshot recovery was in flight",
                event_identity=event.source_event_key,
            )
            self._emit_depth_resnapshot_failure(
                "DEPTH_RESNAPSHOT_STOP_REQUESTED", event.source_event_key
            )
            return self._take_failure()

        replacement = BinanceDepthSnapshotRecord(
            generation_identity=self.generation.source_identity,
            snapshot=snapshot,
            bridge_status=DepthDecision.ACCEPT,
        )
        installed = self._depth_book.install_snapshot(replacement, now=self._wall_clock())
        if installed.state is BinanceDepthDerivedBBOState.INVALIDATED:
            self._fail(
                "DEPTH_RESNAPSHOT_INVALID",
                installed.detail or "replacement depth snapshot did not initialize a valid book",
                event_identity=event.source_event_key,
            )
            self._emit_depth_resnapshot_failure(
                "DEPTH_RESNAPSHOT_INVALID", event.source_event_key
            )
            return (
                replace(replacement, bridge_status=DepthDecision.FAIL),
                *self._take_failure(),
            )
        self._pending_depth_snapshot = replacement
        self._pending_depth_snapshot_since = self._monotonic()
        _emit_market_diagnostic(
            self._diagnostic_observer,
            "depth_resnapshot_received",
            generation_identity=self.generation.source_identity,
            attempt=attempt,
            snapshot_last_update_id=snapshot.last_update_id,
            request_duration_ms=max(0, int(request_duration * 1000)),
            response_bytes=len(response.body),
        )
        outcome = self._depth_book.apply_diff(event, now=self._wall_clock())
        if outcome.state is BinanceDepthDerivedBBOState.INVALIDATED:
            return self._fail_pending_depth_snapshot(
                "DEPTH_RESNAPSHOT_BRIDGE_INVALID",
                outcome.detail or "invalidating depth update did not bridge the replacement snapshot",
                event_identity=event.source_event_key,
            )
        if outcome.snapshot_covered:
            return ()
        if outcome.observation is None:
            return ()
        snapshot_record = replace(
            self._pending_depth_snapshot,
            bridge_status=DepthDecision.ACCEPT,
        )
        self._pending_depth_snapshot = None
        self._pending_depth_snapshot_since = None
        return (
            snapshot_record,
            BinanceDepthDerivedBBOObservationRecord(
                generation=self.generation,
                policy_identity=self.policy.identity,
                source_event=event,
                observation=outcome.observation,
            ),
        )

    def _fail_pending_depth_snapshot(
        self,
        kind: str,
        detail: str,
        *,
        event_identity: str | None = None,
    ) -> tuple[BinanceConnectorRecord, ...]:
        records: list[BinanceConnectorRecord] = []
        if self._pending_depth_snapshot is not None:
            records.append(
                replace(
                    self._pending_depth_snapshot,
                    bridge_status=DepthDecision.FAIL,
                )
            )
            self._pending_depth_snapshot = None
            self._pending_depth_snapshot_since = None
        self._fail(kind, detail, event_identity=event_identity)
        self._emit_depth_resnapshot_failure(kind, event_identity)
        records.extend(self._take_failure())
        return tuple(records)

    def _emit_depth_resnapshot_failure(
        self,
        kind: str,
        event_identity: str | None,
    ) -> None:
        _emit_market_diagnostic(
            self._diagnostic_observer,
            "depth_resnapshot_failed",
            generation_identity=self.generation.source_identity,
            attempt=self._depth_snapshot_recoveries,
            failure_kind=kind,
            source_event_identity=event_identity or "unknown",
        )

    def finish(
        self,
        *,
        check_depth_freshness: bool = True,
    ) -> tuple[BinanceConnectorRecord, ...]:
        if self._finished:
            return self._take_failure()
        self._finished = True
        records = list(
            self._stage_reconciled_records(self._complete_rest_request(wait=True))
        )
        if self._pending_depth_snapshot is not None:
            records.extend(
                self._fail_pending_depth_snapshot(
                    "DEPTH_RESNAPSHOT_BRIDGE_INCOMPLETE",
                    "generation closed before the replacement depth snapshot was bridged",
                )
            )
        if self._failure is None:
            snapshot = self._reconciler.snapshot(
                now=self._wall_clock(),
                monotonic_now=self._monotonic(),
            )
            self._check_aggregate_snapshot(snapshot)
            if self._failure is None and not snapshot.locally_ready and not (
                snapshot.state is BinanceAggregateTradeReconciliationState.QUIET
                and not snapshot.pending_aggregate_ids
                and not check_depth_freshness
            ):
                self._fail(
                    "AGGREGATE_RECONCILIATION_NOT_READY",
                    snapshot.detail or "aggregate-trade reconciliation did not become ready",
                )
            if check_depth_freshness:
                self._check_depth_freshness()
        if self._failure is not None:
            self._pending_reconciled_records.clear()
            retained = tuple(
                record
                for record in records
                if (
                    isinstance(record, BinanceConnectorIncident) and record.fatal
                )
                or (
                    isinstance(record, BinanceDepthSnapshotRecord)
                    and record.bridge_status is DepthDecision.FAIL
                )
            )
            return retained or self._take_failure()
        records.extend(self._drain_reconciled_records())
        records.extend(self._take_failure())
        return tuple(records)

    def _stage_reconciled_records(
        self,
        records: Iterable[BinanceConnectorRecord],
    ) -> tuple[BinanceConnectorRecord, ...]:
        other_records: list[BinanceConnectorRecord] = []
        for record in records:
            if isinstance(record, BinanceAggregateTradeObservationRecord):
                self._pending_reconciled_records.append(record)
            else:
                other_records.append(record)
        return tuple(other_records)

    def _drain_reconciled_records(
        self,
        max_items: int | None = None,
    ) -> tuple[BinanceAggregateTradeObservationRecord, ...]:
        item_count = len(self._pending_reconciled_records)
        if max_items is not None:
            item_count = min(item_count, max_items)
        return tuple(self._pending_reconciled_records.popleft() for _ in range(item_count))

    def cancel(self) -> None:
        self._finished = True
        if self._rest_future is not None and not self._rest_future.done():
            self._rest_future.cancel()

    def _complete_rest_request(
        self,
        *,
        wait: bool,
    ) -> tuple[BinanceConnectorRecord, ...]:
        future = self._rest_future
        if future is None or (not wait and not future.done()):
            return ()
        self._rest_future = None
        if future.cancelled():
            return ()
        if self._failure is not None:
            try:
                future.result()
            except (BinancePublicProtocolError, BinancePublicTransportError):
                return ()
            return ()
        try:
            request = future.result()
        except BinancePublicTransportError as exc:
            if exc.status_code == 418:
                kind = "AGGREGATE_REST_BAN"
            elif exc.status_code == 429:
                kind = "AGGREGATE_REST_RATE_LIMIT"
            else:
                kind = "AGGREGATE_REST_TRANSPORT_ERROR"
            self._fail(kind, str(exc))
            return self._take_failure()
        except BinancePublicProtocolError as exc:
            self._fail("AGGREGATE_REST_INVALID", str(exc))
            return self._take_failure()

        self._next_poll_monotonic = request.next_eligible_monotonic
        if request.disposition is BinanceAggregateTradeRestPollDisposition.WEIGHT_BUDGET_EXHAUSTED:
            self._fail(
                "AGGREGATE_REST_WEIGHT_BUDGET_EXHAUSTED",
                "aggregate-trade REST polling reached its configured weight budget",
            )
            return self._take_failure()
        if request.disposition is BinanceAggregateTradeRestPollDisposition.INTERVAL_NOT_ELAPSED:
            return ()

        bootstrap_before = self._reconciler._bootstrap_started
        outcome = self._poller.apply_request(request)
        if outcome.rest_page is None or outcome.reconciliation is None:
            raise RuntimeError("completed aggregate-trade REST request has no reconciliation")
        self._rest_page_attempted = True
        if self._page_observer is not None:
            self._page_observer(self.generation.source_identity, outcome.rest_page)
        self._check_aggregate_snapshot(outcome.reconciliation.snapshot)
        if (
            self._bootstrap_observer is not None
            and not bootstrap_before
            and self._reconciler._bootstrap_started
            and self._failure is None
        ):
            # Capture only the bounded, fresh tail of the validated latest page.
            # These records never enter the canonical reconciliation output.
            now = self._wall_clock().value
            for observation in outcome.rest_page.observations[-128:]:
                age = (now - observation.aggregate_trade.trade_time.value).total_seconds()
                if -self.policy.max_exchange_future_skew_seconds <= age <= self.policy.max_aggregate_event_age_seconds:
                    self._bootstrap_observer(BinanceAggregateTradeObservationRecord(
                        generation=self.generation, policy_identity=self.policy.identity,
                        observation=observation,
                    ))
        records: list[BinanceConnectorRecord] = [
            BinanceAggregateTradeObservationRecord(
                generation=self.generation,
                policy_identity=self.policy.identity,
                observation=observation,
            )
            for observation in outcome.reconciliation.newly_reconciled
        ]
        records.extend(self._take_failure())
        return tuple(records)

    def _check_aggregate_freshness(self) -> None:
        if not (self._rest_page_attempted or self._aggregate_event_observed):
            return
        snapshot = self._reconciler.snapshot(
            now=self._wall_clock(),
            monotonic_now=self._monotonic(),
        )
        self._check_aggregate_snapshot(snapshot)

    def _check_aggregate_snapshot(
        self,
        snapshot: BinanceAggregateTradeReconciliationSnapshot,
        event_identity: str | None = None,
    ) -> None:
        quiet = snapshot.state is BinanceAggregateTradeReconciliationState.QUIET
        if quiet and not self._quiet:
            self._quiet_notice = BinanceConnectorIncident(
                generation_identity=self.generation.source_identity,
                incident=MarketIncident(
                    "AGGREGATE_TRADE_SOURCE_QUIET", snapshot.detail or "no fresh reconciled trade"
                ),
                fatal=False,
            )
        self._quiet = quiet
        if snapshot.state in {
            BinanceAggregateTradeReconciliationState.UNVERIFIED,
            BinanceAggregateTradeReconciliationState.STALE,
            BinanceAggregateTradeReconciliationState.CONFLICT,
            BinanceAggregateTradeReconciliationState.UNRECOVERABLE,
        }:
            self._fail(
                f"AGGREGATE_RECONCILIATION_{snapshot.state.value}",
                snapshot.detail or "aggregate-trade reconciliation failed",
                event_identity=event_identity,
            )

    def _check_depth_freshness(self) -> None:
        outcome = self._depth_book.check_freshness(now=self._wall_clock())
        if outcome.state is BinanceDepthDerivedBBOState.INVALIDATED:
            self._fail(
                "DEPTH_DERIVED_BBO_STALE",
                outcome.detail or "depth-derived BBO freshness failed",
            )

    def _fail(
        self,
        kind: str,
        detail: str,
        *,
        event_identity: str | None = None,
    ) -> None:
        if self._failure is None:
            self._failure = BinanceConnectorIncident(
                generation_identity=self.generation.source_identity,
                incident=MarketIncident(kind, detail, event_identity),
                fatal=True,
            )

    def _take_failure(self) -> tuple[BinanceConnectorIncident, ...]:
        if self._failure is None or self._failure_emitted:
            return ()
        self._failure_emitted = True
        return (self._failure,)


class _StreamSequenceTracker:
    def __init__(self, max_entries: int) -> None:
        self._max_entries = max_entries
        self._highest: dict[str, int] = {}
        self._seen: dict[str, dict[str, str]] = {}
        self._order: dict[str, deque[str]] = {}

    def classify(self, event: BinancePublicMarketEvent) -> str:
        scope = event.source_sequence_scope
        seen = self._seen.get(scope, {})
        previous = seen.get(event.source_event_key)
        if previous is not None:
            return "DUPLICATE" if previous == event.content_fingerprint else "CONFLICT"
        highest = self._highest.get(scope)
        if highest is not None:
            if event.source_sequence < highest:
                return "OUT_OF_ORDER"
            if event.source_sequence == highest:
                return "CONFLICT"
        return "ACCEPT"

    def remember(self, event: BinancePublicMarketEvent) -> None:
        scope = event.source_sequence_scope
        self._highest[scope] = event.source_sequence
        seen = self._seen.setdefault(scope, {})
        order = self._order.setdefault(scope, deque())
        seen[event.source_event_key] = event.content_fingerprint
        order.append(event.source_event_key)
        while len(order) > self._max_entries:
            seen.pop(order.popleft(), None)


class BinancePublicMarketDataConnector:
    def __init__(
        self,
        config: BinancePublicMarketDataConfig,
        *,
        websocket_transport: BinancePublicWebSocketTransport | None = None,
        depth_rest_transport: BinancePublicDepthRestTransport | None = None,
        aggregate_trade_rest_transport: BinancePublicAggregateTradesRestTransport | None = None,
        wall_clock: Callable[[], DomainTime] | None = None,
        monotonic_clock: Callable[[], float] | None = None,
        sleeper: Callable[[float], None] | None = None,
        generation_identity_factory: Callable[[], str] | None = None,
        diagnostic_observer: Callable[[Mapping[str, int | str]], None] | None = None,
        bootstrap_observer: Callable[[BinanceAggregateTradeObservationRecord], None] | None = None,
        page_observer: Callable[[str, BinanceAggregateTradeRestPage], None] | None = None,
    ) -> None:
        self.config = config
        self._websocket_transport = websocket_transport or WebsocketsBinancePublicTransport()
        self._depth_rest_transport = depth_rest_transport or UrllibBinancePublicDepthRestTransport(
            market_data_environment=config.market_data_environment
        )
        self._aggregate_trade_rest_transport = (
            aggregate_trade_rest_transport
            or UrllibBinancePublicAggregateTradesRestTransport(
                market_data_environment=config.market_data_environment
            )
        )
        self._wall_clock = wall_clock or _utc_now
        self._monotonic = monotonic_clock or time.monotonic
        self._sleep = sleeper or time.sleep
        self._diagnostic_observer = diagnostic_observer
        self._bootstrap_observer = bootstrap_observer
        self._page_observer = page_observer
        if generation_identity_factory is not None:
            self._generation_identity_factory = generation_identity_factory
        elif config.market_data_environment is BinancePublicMarketDataEnvironment.TESTNET:
            self._generation_identity_factory = lambda: content_identity(
                "binance-spot-testnet-market-generation/v1",
                {"symbol": config.symbol, "nonce": uuid.uuid4().hex},
            )
        else:
            self._generation_identity_factory = lambda: (
                f"binance-spot-public:{config.symbol}:{uuid.uuid4().hex}"
            )
        self._arrival_order_lock = threading.Lock()
        self._arrival_order = 0

    def _next_arrival_order(self) -> int:
        with self._arrival_order_lock:
            self._arrival_order += 1
            return self._arrival_order

    def records(
        self,
        *,
        stop_event: threading.Event | None = None,
        max_reconnects: int | None = None,
    ) -> Iterator[BinanceConnectorRecord]:
        reconnect_limit = self.config.max_reconnects if max_reconnects is None else max_reconnects
        if type(reconnect_limit) is not int or reconnect_limit < 0:
            raise ValueError("max_reconnects must be a non-negative integer")
        predecessor: MarketDataGeneration | None = None
        reconnects_used = 0
        post_handoff_continuity: _PostHandoffContinuity | None = None
        handoff_integrity_failure = False
        observation_pipeline: _BinanceGenerationObservationPipeline | None = None
        observation_generation_identity: str | None = None
        rest_executor: ThreadPoolExecutor | None = None
        pipeline_extra_source_bytes = 0
        source_pipeline_failed = False
        source_pipeline_failure_reason: str | None = None
        active = self._new_generation_worker(
            predecessor=predecessor,
            stop_event=stop_event,
            incoming_continuity="new",
            arm_rotation=True,
        )
        active_start: BinanceGenerationStarted | None = None
        active_closed: BinanceGenerationClosed | None = None

        def account_pipeline_records(
            records: Iterable[BinanceConnectorRecord],
        ) -> tuple[BinanceConnectorRecord, ...]:
            nonlocal pipeline_extra_source_bytes
            materialized = tuple(records)
            pipeline_extra_source_bytes += sum(
                len(record.snapshot.source_payload.encode("utf-8"))
                for record in materialized
                if isinstance(record, BinanceDepthSnapshotRecord)
            )
            return materialized

        def tick_observation_pipeline(
            *,
            drain_reconciled: bool = True,
        ) -> Iterator[BinanceConnectorRecord]:
            nonlocal source_pipeline_failed, source_pipeline_failure_reason
            if observation_pipeline is None:
                return
            stop_requested = stop_event is not None and stop_event.is_set()
            yield from account_pipeline_records(
                observation_pipeline.tick(
                    check_depth_freshness=not stop_requested,
                    drain_reconciled=drain_reconciled,
                )
            )
            if observation_pipeline.failed:
                source_pipeline_failed = True
                failure = observation_pipeline.failure_incident
                source_pipeline_failure_reason = (
                    failure.incident.kind if failure is not None else None
                )
                active.cancel()

        try:
            while True:
                if observation_pipeline is not None:
                    yield from tick_observation_pipeline()
                item = active.receive(timeout=self.config.receive_poll_seconds)
                if isinstance(item, _GenerationMarketEvent) and observation_pipeline is not None:
                    # Check freshness after the blocking receive, but leave the
                    # staged REST page untouched so the event can reach depth
                    # admission before another reconciliation slice is emitted.
                    yield from tick_observation_pipeline(drain_reconciled=False)
                if item is None:
                    if stop_event is not None and stop_event.is_set():
                        active.cancel()
                    continue
                if isinstance(item, _WorkerDone):
                    if active_closed is None:
                        return
                    if (
                        reconnects_used >= reconnect_limit
                        or (stop_event is not None and stop_event.is_set())
                        or self._reconnect_must_stop(active_closed.generation.closure_reason)
                        or handoff_integrity_failure
                        or source_pipeline_failed
                    ):
                        return
                    delay = min(
                        self.config.reconnect_initial_seconds * (2**reconnects_used),
                        self.config.reconnect_max_seconds,
                    )
                    reconnects_used += 1
                    self._sleep(delay)
                    predecessor = active_closed.generation
                    active = self._new_generation_worker(
                        predecessor=predecessor,
                        stop_event=stop_event,
                        incoming_continuity="gap",
                        arm_rotation=True,
                    )
                    active_start = None
                    active_closed = None
                    post_handoff_continuity = None
                    handoff_integrity_failure = False
                    continue
                if isinstance(item, _GenerationConnectionReady):
                    continue
                if isinstance(item, _PlannedRotationRequested):
                    if observation_pipeline is not None:
                        yield from account_pipeline_records(observation_pipeline.finish())
                        if observation_pipeline.failed:
                            failure = observation_pipeline.failure_incident
                            source_pipeline_failure_reason = (
                                failure.incident.kind if failure is not None else None
                            )
                        else:
                            source_pipeline_failure_reason = (
                                "AGGREGATE_RECONCILIATION_ROTATION_UNSUPPORTED"
                            )
                            yield BinanceConnectorIncident(
                                generation_identity=observation_pipeline.generation.source_identity,
                                incident=MarketIncident(
                                    source_pipeline_failure_reason,
                                    "planned rotation is not admitted by the initial-generation "
                                    "aggregate reconciliation path",
                                ),
                                fatal=True,
                            )
                        source_pipeline_failed = True
                        observation_pipeline = None
                        active.cancel()
                        return
                    if active_start is None:
                        raise RuntimeError("planned rotation preceded generation start evidence")
                    rotation_requested = True
                    while rotation_requested:
                        assert active_start is not None
                        outcome = yield from self._planned_rotation_handoff(
                            predecessor_worker=active,
                            predecessor_start=active_start,
                            deadline_monotonic=item.deadline_monotonic,
                            stop_event=stop_event,
                        )
                        if outcome.accepted:
                            if outcome.successor is None or outcome.successor_start is None:
                                raise RuntimeError("accepted rotation has no successor generation")
                            if outcome.post_handoff_continuity is None:
                                raise RuntimeError(
                                    "accepted rotation has no bounded overlap history"
                                )
                            active = outcome.successor
                            active_start = outcome.successor_start
                            active.incoming_continuity = "proven"
                            active.rotation_armed.set()
                            active_closed = None
                            post_handoff_continuity = outcome.post_handoff_continuity
                            handoff_integrity_failure = False
                            rotation_requested = outcome.successor_rotation_pending
                            continue
                        post_handoff_continuity = None
                        active_closed = outcome.predecessor_closed
                        if (
                            active_closed is None
                            or outcome.stop_retries
                            or reconnects_used >= reconnect_limit
                            or (stop_event is not None and stop_event.is_set())
                            or self._reconnect_must_stop(active_closed.generation.closure_reason)
                        ):
                            return
                        delay = min(
                            self.config.reconnect_initial_seconds * (2**reconnects_used),
                            self.config.reconnect_max_seconds,
                        )
                        reconnects_used += 1
                        self._sleep(delay)
                        predecessor = active_closed.generation
                        active = self._new_generation_worker(
                            predecessor=predecessor,
                            stop_event=stop_event,
                            incoming_continuity="gap",
                            arm_rotation=True,
                        )
                        active_start = None
                        active_closed = None
                        post_handoff_continuity = None
                        handoff_integrity_failure = False
                        rotation_requested = False
                elif isinstance(item, BinanceGenerationStarted):
                    active_start = self._with_generation_continuity(
                        item,
                        active.incoming_continuity,
                    )
                    yield active_start
                    if (
                        self.config.aggregate_trade_reconciliation_policy is not None
                        and not source_pipeline_failed
                    ):
                        if observation_generation_identity is not None:
                            source_pipeline_failed = True
                            source_pipeline_failure_reason = (
                                "AGGREGATE_RECONCILIATION_RECONNECT_UNSUPPORTED"
                            )
                            yield BinanceConnectorIncident(
                                generation_identity=active_start.generation.source_identity,
                                incident=MarketIncident(
                                    source_pipeline_failure_reason,
                                    "aggregate reconciliation is not restored across "
                                    "transport generations",
                                ),
                                fatal=True,
                            )
                            active.cancel()
                        elif rest_executor is None:
                            rest_executor = ThreadPoolExecutor(
                                max_workers=1,
                                thread_name_prefix=(
                                    f"binance-aggregate-rest-{self.config.symbol.lower()}"
                                ),
                            )
                            observation_pipeline = _BinanceGenerationObservationPipeline(
                                generation=active_start.generation,
                                config=self.config,
                                rest_transport=self._aggregate_trade_rest_transport,
                                depth_rest_transport=self._depth_rest_transport,
                                rest_executor=rest_executor,
                                wall_clock=self._wall_clock,
                                monotonic_clock=self._monotonic,
                                stop_event=stop_event,
                                diagnostic_observer=self._diagnostic_observer,
                                bootstrap_observer=self._bootstrap_observer,
                                page_observer=self._page_observer,
                            )
                            observation_generation_identity = (
                                active_start.generation.source_identity
                            )
                        else:
                            raise RuntimeError("aggregate REST executor exists without a pipeline")
                elif isinstance(item, BinanceDepthSnapshotRecord):
                    pipeline_records = account_pipeline_records(
                        observation_pipeline.install_depth_snapshot(item)
                        if observation_pipeline is not None
                        else ()
                    )
                    yield item
                    yield from pipeline_records
                    if observation_pipeline is not None and observation_pipeline.failed:
                        source_pipeline_failed = True
                        failure = observation_pipeline.failure_incident
                        source_pipeline_failure_reason = (
                            failure.incident.kind if failure is not None else None
                        )
                        active.cancel()
                elif isinstance(item, BinanceGenerationClosed):
                    if observation_pipeline is not None:
                        stop_requested = item.generation.closure_reason == "STOP_REQUESTED"
                        # The BBO may naturally age while a stopped generation
                        # flushes REST; no observations are used after this boundary.
                        yield from account_pipeline_records(
                            observation_pipeline.finish(
                                check_depth_freshness=not stop_requested
                            )
                        )
                        if observation_pipeline.failed:
                            source_pipeline_failed = True
                            failure = observation_pipeline.failure_incident
                            source_pipeline_failure_reason = (
                                failure.incident.kind if failure is not None else None
                            )
                        observation_pipeline = None
                    if pipeline_extra_source_bytes:
                        item = replace(
                            item,
                            metrics=replace(
                                item.metrics,
                                source_bytes_retained=(
                                    item.metrics.source_bytes_retained
                                    + pipeline_extra_source_bytes
                                ),
                            ),
                        )
                        pipeline_extra_source_bytes = 0
                    active_closed = self._with_generation_continuity(
                        item,
                        active.incoming_continuity,
                    )
                    if source_pipeline_failed:
                        active_closed = replace(
                            active_closed,
                            generation=replace(
                                active_closed.generation,
                                continuity="gap",
                                closure_reason=(
                                    source_pipeline_failure_reason
                                    or "AGGREGATE_RECONCILIATION_FAILED"
                                ),
                            ),
                            depth_decision=DepthDecision.FAIL,
                            quality=CaptureQuality.FAILED,
                        )
                    yield active_closed
                elif isinstance(item, _GenerationMarketEvent):
                    if handoff_integrity_failure:
                        yield BinanceConnectorIncident(
                            generation_identity=item.event.generation_identity,
                            incident=MarketIncident(
                                "ROTATION_EVENT_AFTER_INTEGRITY_FAILURE",
                                "source event was refused after rotation continuity failed; "
                                f"payload={item.event.source_payload}",
                                item.event.source_event_key,
                            ),
                            fatal=True,
                        )
                        active.cancel()
                        continue
                    if (
                        post_handoff_continuity is not None
                        and active.incoming_continuity == "proven"
                    ):
                        disposition = post_handoff_continuity.classify(
                            item.event,
                            self._monotonic(),
                        )
                        if disposition == "DUPLICATE":
                            yield BinanceConnectorIncident(
                                generation_identity=item.event.generation_identity,
                                incident=MarketIncident(
                                    "ROTATION_LATE_DUPLICATE_SUPPRESSED",
                                    "suppressed an exact successor duplicate from bounded "
                                    "stream-scoped predecessor overlap",
                                    item.event.source_event_key,
                                ),
                                fatal=False,
                            )
                            continue
                        if disposition in {"CONTRADICTION", "OUT_OF_ORDER"}:
                            handoff_integrity_failure = True
                            active.cancel()
                            kind = (
                                "ROTATION_LATE_EVENT_CONTRADICTION"
                                if disposition == "CONTRADICTION"
                                else "ROTATION_LATE_EVENT_OUT_OF_ORDER"
                            )
                            yield BinanceConnectorIncident(
                                generation_identity=item.event.generation_identity,
                                incident=MarketIncident(
                                    kind,
                                    f"{item.event.source_sequence_scope} source identity "
                                    f"{item.event.source_event_key} failed post-handoff "
                                    f"{disposition.lower()} validation; "
                                    f"payload={item.event.source_payload}",
                                    item.event.source_event_key,
                                ),
                                fatal=True,
                            )
                            continue
                    pipeline_records = account_pipeline_records(
                        observation_pipeline.observe_event(
                            item.event,
                            received_monotonic=item.received_monotonic,
                        )
                        if observation_pipeline is not None
                        else ()
                    )
                    accepted_depth_snapshots = tuple(
                        record
                        for record in pipeline_records
                        if isinstance(record, BinanceDepthSnapshotRecord)
                        and record.bridge_status is DepthDecision.ACCEPT
                    )
                    if accepted_depth_snapshots:
                        # The snapshot is emitted only after its bridge was
                        # proven, but must precede that bridge diff in capture
                        # order so replay starts its depth cursor at the new ID.
                        yield from accepted_depth_snapshots
                    yield item.event
                    yield from (
                        record
                        for record in pipeline_records
                        if record not in accepted_depth_snapshots
                    )
                    if observation_pipeline is not None and observation_pipeline.failed:
                        source_pipeline_failed = True
                        failure = observation_pipeline.failure_incident
                        source_pipeline_failure_reason = (
                            failure.incident.kind if failure is not None else None
                        )
                        active.cancel()
                else:
                    yield item
        finally:
            if observation_pipeline is not None:
                observation_pipeline.cancel()
            try:
                active.abandon()
                active.join(
                    timeout=(
                        self.config.connection_timeout_seconds
                        + self.config.close_timeout_seconds
                        + self.config.receive_poll_seconds
                    )
                )
                active.ensure_stopped()
            finally:
                if rest_executor is not None:
                    rest_executor.shutdown(wait=True, cancel_futures=True)

    def _new_generation_worker(
        self,
        *,
        predecessor: MarketDataGeneration | None,
        stop_event: threading.Event | None,
        incoming_continuity: str,
        arm_rotation: bool,
    ) -> _GenerationWorker:
        rotation_control = _RotationHandoff()
        rotation_armed = threading.Event()
        if arm_rotation:
            rotation_armed.set()
        cancel_event = threading.Event()
        records = self._records_one_generation(
            predecessor=predecessor,
            stop_event=stop_event,
            cancel_event=cancel_event,
            rotation_control=rotation_control,
            rotation_armed=rotation_armed,
        )
        return _GenerationWorker(
            records,
            rotation_control=rotation_control,
            rotation_armed=rotation_armed,
            cancel_event=cancel_event,
            incoming_continuity=incoming_continuity,
            mailbox_capacity=self.config.generation_mailbox_capacity,
        )

    @staticmethod
    def _with_generation_continuity(
        record: _ConnectorRecord,
        continuity: str,
    ) -> _ConnectorRecord:
        if isinstance(record, BinanceGenerationStarted):
            return replace(
                record,
                generation=replace(record.generation, continuity=continuity),
            )
        if isinstance(record, BinanceGenerationClosed):
            closure_continuity = (
                "gap"
                if record.quality is CaptureQuality.FAILED
                or record.depth_decision is DepthDecision.FAIL
                else continuity
            )
            return replace(
                record,
                generation=replace(
                    record.generation,
                    continuity=closure_continuity,
                ),
            )
        return record

    @staticmethod
    def _reconnect_must_stop(closure_reason: str | None) -> bool:
        return closure_reason in {
            "DEPTH_REST_RATE_LIMIT",
            "DEPTH_REST_BAN",
            "WEBSOCKET_RATE_LIMIT",
            "WEBSOCKET_BAN",
        }

    def _planned_rotation_handoff(
        self,
        *,
        predecessor_worker: _GenerationWorker,
        predecessor_start: BinanceGenerationStarted,
        deadline_monotonic: float,
        stop_event: threading.Event | None,
    ) -> Generator[BinanceConnectorRecord, None, _PlannedRotationOutcome]:
        config = self.config
        predecessor_control = predecessor_worker.rotation_control
        successor_worker = self._new_generation_worker(
            predecessor=predecessor_start.generation,
            stop_event=stop_event,
            incoming_continuity="gap",
            arm_rotation=False,
        )
        successor_records: list[BinanceConnectorRecord] = []
        successor_kline_receipts: dict[str, float] = {}
        successor_record_count = 0
        successor_buffer_bytes = 0
        overlap_keys: dict[tuple[str, str], str] = {}
        predecessor_history: dict[tuple[str, str], tuple[str, int]] = {}
        predecessor_history_order: deque[tuple[str, str]] = deque()
        predecessor_history_bytes = 0
        successor_events: dict[tuple[str, str], tuple[str, int]] = {}
        duplicate_keys: set[tuple[str, str]] = set()
        predecessor_highest: dict[str, int] = {}
        matched_scopes: set[str] = set()
        overlap_map_bytes = 0
        overlap_map_records = 0
        successor_ready_order: int | None = None
        successor_start: BinanceGenerationStarted | None = None
        successor_close: BinanceGenerationClosed | None = None
        predecessor_close: BinanceGenerationClosed | None = None
        successor_snapshot_bridged = False
        successor_rotation_pending = False
        accepting = False
        successor_handed_off = False
        consumer_abandoned = False
        handoff_close_deadline: float | None = None
        failure: tuple[str, str] | None = None
        stop_retries = False

        def fail(kind: str, detail: str) -> None:
            nonlocal failure
            if failure is None:
                failure = (kind, detail)

        def record_size(record: BinanceConnectorRecord | _GenerationMarketEvent) -> int:
            if isinstance(record, _GenerationMarketEvent):
                record = record.event
            if isinstance(record, BinancePublicMarketEvent):
                return len(record.source_payload.encode("utf-8")) + 1024
            if isinstance(record, BinanceDepthSnapshotRecord):
                return len(record.snapshot.source_payload.encode("utf-8")) + 512
            if isinstance(record, BinanceConnectorIncident):
                return len(record.incident.detail.encode("utf-8")) + 512
            return 1024

        def overlap_entry_size(key: tuple[str, str], fingerprint: str) -> int:
            return (
                len(key[0].encode("utf-8"))
                + len(key[1].encode("utf-8"))
                + len(fingerprint.encode("ascii"))
                + 256
            )

        def check_buffer_limits() -> None:
            if (
                successor_record_count + overlap_map_records + len(predecessor_history)
                > config.max_rotation_buffer_records
                or successor_buffer_bytes + overlap_map_bytes + predecessor_history_bytes
                > config.max_rotation_buffer_bytes
            ):
                fail(
                    "PLANNED_ROTATION_BUFFER_OVERFLOW",
                    "bounded stream-scoped overlap evidence exceeded its record or byte limit",
                )

        def append_successor_record(
            record: BinanceConnectorRecord | _GenerationMarketEvent,
        ) -> None:
            nonlocal successor_record_count, successor_buffer_bytes, successor_start
            if isinstance(record, _GenerationMarketEvent):
                if (
                    config.testnet_kline_queue_age_seconds is not None
                    and record.event.closed_kline is not None
                ):
                    successor_kline_receipts[record.event.source_event_key] = (
                        record.received_monotonic
                    )
                record = record.event
            if isinstance(record, BinanceGenerationStarted):
                successor_start = record
            if isinstance(record, BinanceGenerationClosed):
                return
            successor_record_count += 1
            successor_buffer_bytes += record_size(record)
            successor_records.append(record)
            check_buffer_limits()

        def remember_overlap_key(key: tuple[str, str], fingerprint: str) -> None:
            nonlocal overlap_map_bytes, overlap_map_records
            existing = overlap_keys.get(key)
            if existing is not None:
                if existing != fingerprint:
                    fail(
                        "PLANNED_ROTATION_OVERLAP_CONTRADICTION",
                        f"{key[0]} source identity {key[1]} has different content",
                    )
                return
            overlap_keys[key] = fingerprint
            overlap_map_records += 1
            overlap_map_bytes += overlap_entry_size(key, fingerprint)
            check_buffer_limits()

        def remember_predecessor_event(
            event: BinancePublicMarketEvent,
            received_order: int,
        ) -> None:
            nonlocal predecessor_history_bytes
            key = (event.source_sequence_scope, event.source_event_key)
            previous = predecessor_history.get(key)
            if previous is not None and previous[0] != event.content_fingerprint:
                fail(
                    "PLANNED_ROTATION_OVERLAP_CONTRADICTION",
                    f"predecessor {key[0]} identity {key[1]} changed content",
                )
                return
            if previous is None:
                predecessor_history[key] = (
                    event.content_fingerprint,
                    received_order,
                )
                predecessor_history_order.append(key)
                predecessor_history_bytes += overlap_entry_size(
                    key,
                    event.content_fingerprint,
                )
                while len(predecessor_history_order) > config.max_rotation_buffer_records:
                    expired_key = predecessor_history_order.popleft()
                    expired = predecessor_history.pop(expired_key, None)
                    if expired is not None:
                        predecessor_history_bytes -= overlap_entry_size(
                            expired_key,
                            expired[0],
                        )
                check_buffer_limits()
            predecessor_highest[event.source_sequence_scope] = event.source_sequence
            if successor_ready_order is not None and received_order > successor_ready_order:
                remember_overlap_key(key, event.content_fingerprint)
                successor_fingerprint = successor_events.get(key)
                if successor_fingerprint is not None:
                    if successor_fingerprint[0] != event.content_fingerprint:
                        fail(
                            "PLANNED_ROTATION_OVERLAP_CONTRADICTION",
                            f"{key[0]} source identity {key[1]} has different content",
                        )
                    elif successor_fingerprint[1] > successor_ready_order:
                        matched_scopes.add(key[0])
                        duplicate_keys.add(key)

        def remember_successor_event(
            event: BinancePublicMarketEvent,
            received_order: int,
        ) -> None:
            key = (event.source_sequence_scope, event.source_event_key)
            if key not in successor_events:
                successor_events[key] = (event.content_fingerprint, received_order)
                remember_overlap_key(key, event.content_fingerprint)
            elif successor_events[key][0] != event.content_fingerprint:
                fail(
                    "PLANNED_ROTATION_OVERLAP_CONTRADICTION",
                    f"successor {key[0]} identity {key[1]} changed content",
                )
                return
            previous = predecessor_history.get(key)
            if previous is not None:
                if previous[0] != event.content_fingerprint:
                    fail(
                        "PLANNED_ROTATION_OVERLAP_CONTRADICTION",
                        f"{key[0]} source identity {key[1]} has different content",
                    )
                    return
                duplicate_keys.add(key)
                if (
                    successor_ready_order is not None
                    and previous[1] > successor_ready_order
                    and received_order > successor_ready_order
                ):
                    matched_scopes.add(key[0])
            elif event.source_sequence <= predecessor_highest.get(event.source_sequence_scope, 0):
                fail(
                    "PLANNED_ROTATION_OVERLAP_ORDER_CONFLICT",
                    f"{event.source_sequence_scope} successor sequence "
                    f"{event.source_sequence} is not a retained predecessor duplicate",
                )

        def apply_ready_order(ready_order: int) -> None:
            nonlocal successor_ready_order
            successor_ready_order = ready_order
            for key, (fingerprint, received_order) in tuple(predecessor_history.items()):
                if received_order > ready_order:
                    remember_overlap_key(key, fingerprint)
                    successor_fingerprint = successor_events.get(key)
                    if successor_fingerprint is not None:
                        if successor_fingerprint[0] != fingerprint:
                            fail(
                                "PLANNED_ROTATION_OVERLAP_CONTRADICTION",
                                f"{key[0]} source identity {key[1]} has different content",
                            )
                        elif successor_fingerprint[1] > ready_order:
                            matched_scopes.add(key[0])
                            duplicate_keys.add(key)

        def missing_scopes() -> tuple[str, ...]:
            return tuple(sorted(set(config.stream_names) - matched_scopes))

        def drain_worker(
            worker: _GenerationWorker,
            *,
            is_predecessor: bool,
        ) -> bool:
            nonlocal predecessor_close, successor_close, successor_rotation_pending
            nonlocal successor_snapshot_bridged
            item = worker.receive(timeout=0)
            if item is None:
                return False
            if isinstance(item, _WorkerDone):
                return True
            if isinstance(item, _GenerationConnectionReady):
                if not is_predecessor:
                    apply_ready_order(item.ready_order)
                return False
            if isinstance(item, _PlannedRotationRequested):
                if not is_predecessor:
                    successor_rotation_pending = True
                return False
            if is_predecessor:
                if isinstance(item, BinanceGenerationClosed):
                    predecessor_close = self._with_generation_continuity(
                        item,
                        predecessor_worker.incoming_continuity,
                    )
                    return False
                if isinstance(item, _GenerationMarketEvent):
                    remember_predecessor_event(item.event, item.received_order)
                    item = item.event
                if isinstance(item, BinanceConnectorIncident) and item.fatal:
                    fail(
                        "PLANNED_ROTATION_PREDECESSOR_FAILED",
                        item.incident.detail,
                    )
                yield_record = self._with_generation_continuity(
                    item,
                    predecessor_worker.incoming_continuity,
                )
                yield_records.append(yield_record)
                return False
            if isinstance(item, BinanceGenerationClosed):
                successor_close = item
                return False
            if isinstance(item, _GenerationMarketEvent):
                if successor_ready_order is None:
                    fail(
                        "PLANNED_ROTATION_SUCCESSOR_NOT_READY",
                        "successor emitted a market event before connection-ready evidence",
                    )
                else:
                    remember_successor_event(item.event, item.received_order)
            append_successor_record(item)
            if isinstance(item, BinanceDepthSnapshotRecord):
                successor_snapshot_bridged = (
                    item.bridge_status is DepthDecision.ACCEPT
                    and item.generation_identity
                    == (successor_start.generation.source_identity if successor_start else None)
                )
            if isinstance(item, BinanceConnectorIncident) and item.fatal:
                fail("PLANNED_ROTATION_SUCCESSOR_FAILED", item.incident.detail)
            return False

        yield_records: list[BinanceConnectorRecord] = []
        try:
            while failure is None:
                if stop_event is not None and stop_event.is_set():
                    stop_retries = True
                    fail("PLANNED_ROTATION_STOPPED", "operator stop arrived during handoff")
                    break

                try:
                    predecessor_done = drain_worker(
                        predecessor_worker,
                        is_predecessor=True,
                    )
                except BaseException as exc:
                    predecessor_done = True
                    fail(
                        "PLANNED_ROTATION_PREDECESSOR_FAILED",
                        type(exc).__name__,
                    )
                for record in yield_records:
                    yield record
                yield_records.clear()
                try:
                    successor_done = drain_worker(
                        successor_worker,
                        is_predecessor=False,
                    )
                except BaseException as exc:
                    successor_done = True
                    fail(
                        "PLANNED_ROTATION_SUCCESSOR_FAILED",
                        type(exc).__name__,
                    )

                if predecessor_done and predecessor_close is None:
                    fail(
                        "PLANNED_ROTATION_PREDECESSOR_FAILED",
                        "predecessor ended without generation-close evidence",
                    )
                if successor_done and successor_close is None:
                    fail(
                        "PLANNED_ROTATION_SUCCESSOR_FAILED",
                        "successor ended without generation-close evidence",
                    )
                if successor_close is not None:
                    if self._reconnect_must_stop(successor_close.generation.closure_reason):
                        stop_retries = True
                    fail(
                        "PLANNED_ROTATION_SUCCESSOR_CLOSED",
                        "successor closed before predecessor retirement completed",
                    )
                if predecessor_close is not None:
                    if predecessor_close.generation.closure_reason != "PLANNED_ROTATED":
                        fail(
                            "PLANNED_ROTATION_PREDECESSOR_CLOSE_FAILED",
                            predecessor_close.generation.closure_reason
                            or "predecessor did not close after a proven handoff",
                        )
                    elif not accepting:
                        fail(
                            "PLANNED_ROTATION_PREDECESSOR_CLOSED_EARLY",
                            "predecessor closed before overlap proof was accepted",
                        )
                    else:
                        break

                if failure is not None:
                    break
                if (
                    successor_snapshot_bridged
                    and successor_ready_order is not None
                    and set(config.stream_names).issubset(matched_scopes)
                    and not accepting
                ):
                    accepting = True
                    handoff_close_deadline = (
                        self._monotonic()
                        + 2 * config.close_timeout_seconds
                        + config.receive_poll_seconds
                    )
                    predecessor_control.accept()
                if not accepting and self._monotonic() >= deadline_monotonic:
                    missing = missing_scopes()
                    missing_detail = ", ".join(missing) if missing else "none"
                    fail(
                        "PLANNED_ROTATION_OVERLAP_MISSING",
                        f"overlap deadline expired; missing stream scopes: {missing_detail}",
                    )
                if (
                    accepting
                    and handoff_close_deadline is not None
                    and self._monotonic() >= handoff_close_deadline
                ):
                    fail(
                        "PLANNED_ROTATION_PREDECESSOR_CLOSE_TIMEOUT",
                        "predecessor did not close within the bounded handoff cleanup window",
                    )
                if failure is None and not yield_records:
                    time.sleep(min(config.receive_poll_seconds, 0.01))

            def replay_timing_failure(record: BinanceConnectorRecord) -> tuple[str, str] | None:
                if not isinstance(record, BinancePublicMarketEvent) or record.closed_kline is None:
                    return None
                received = successor_kline_receipts.get(record.source_event_key)
                limit = config.testnet_kline_queue_age_seconds
                if received is None or limit is None:
                    return None
                age = self._monotonic() - received
                if age < 0:
                    return (
                        "CLOCK_REGRESSION",
                        "monotonic receive clock moved backward during rotation replay",
                    )
                if age > limit:
                    return (
                        "STALE_MARKET_EVENT",
                        f"queue_age_ms={age * 1000:.3f}; limit_ms={limit * 1000:.3f}; "
                        f"clock_domain=monotonic; phase=rotation_replay; stream={record.stream_name}",
                    )
                return None

            # Keep source receipt provenance through the additional rotation
            # buffer. Recheck before publishing a successor Kline.
            replayed_records = 0
            predecessor_emitted = False
            if failure is None and predecessor_close is not None:
                for record in successor_records:
                    if isinstance(record, BinancePublicMarketEvent):
                        key = (record.source_sequence_scope, record.source_event_key)
                        previous = predecessor_history.get(key)
                        if previous is not None and previous[0] == record.content_fingerprint:
                            duplicate_keys.add(key)
                        elif record.source_sequence <= predecessor_highest.get(
                            record.source_sequence_scope, 0
                        ):
                            failure = (
                                "PLANNED_ROTATION_OVERLAP_ORDER_CONFLICT",
                                f"{record.source_sequence_scope} successor sequence "
                                f"{record.source_sequence} is not newer than the predecessor",
                            )
                            break
                        else:
                            failure = replay_timing_failure(record)
                            if failure is not None:
                                break
                if failure is None:
                    successor_start_record: BinanceGenerationStarted | None = None
                    suppressed = 0
                    assert predecessor_close is not None
                    predecessor_emitted = True
                    yield predecessor_close
                    for record in successor_records:
                        replayed_records += 1
                        if isinstance(record, BinancePublicMarketEvent):
                            key = (record.source_sequence_scope, record.source_event_key)
                            if key in duplicate_keys:
                                suppressed += 1
                                continue
                            failure = replay_timing_failure(record)
                            if failure is not None:
                                break
                        formatted = self._with_generation_continuity(record, "proven")
                        if isinstance(formatted, BinanceGenerationStarted):
                            successor_start_record = formatted
                        yield formatted
                    if suppressed and failure is None:
                        assert successor_start is not None
                        yield BinanceConnectorIncident(
                            generation_identity=successor_start.generation.source_identity,
                            incident=MarketIncident(
                                "ROTATION_OVERLAP_DEDUPLICATED",
                                f"suppressed {suppressed} exact successor duplicates across "
                                "stream-scoped overlap",
                                None,
                            ),
                            fatal=False,
                        )
                    if failure is None and successor_start_record is None:
                        failure = (
                            "PLANNED_ROTATION_EVIDENCE_INCOMPLETE",
                            "handoff closed without successor start or predecessor close evidence",
                        )
                    if failure is None:
                        assert successor_start_record is not None
                        successor_handed_off = True
                        post_handoff_continuity = _PostHandoffContinuity(
                            event_fingerprints={
                                key: fingerprint
                                for key, (fingerprint, _) in predecessor_history.items()
                            },
                            highest_sequences=dict(predecessor_highest),
                            expires_at_monotonic=(
                                self._monotonic() + config.rotation_overlap_timeout_seconds
                            ),
                        )
                        return _PlannedRotationOutcome(
                            accepted=True,
                            successor=successor_worker,
                            successor_start=successor_start_record,
                            predecessor_closed=predecessor_close,
                            post_handoff_continuity=post_handoff_continuity,
                            stop_retries=False,
                            successor_rotation_pending=successor_rotation_pending,
                        )

            failure_kind, failure_detail = failure or (
                "PLANNED_ROTATION_OVERLAP_FAILED",
                "planned rotation continuity could not be proven",
            )
            predecessor_control.reject(failure_kind, failure_detail)
            successor_worker.cancel()
            cleanup_deadline = (
                self._monotonic()
                + config.connection_timeout_seconds
                + 2 * config.close_timeout_seconds
                + config.receive_poll_seconds
            )
            while (
                predecessor_close is None or successor_close is None
            ) and self._monotonic() < cleanup_deadline:
                for worker, is_predecessor in (
                    (predecessor_worker, True),
                    (successor_worker, False),
                ):
                    try:
                        completed = drain_worker(worker, is_predecessor=is_predecessor)
                    except BaseException:
                        completed = True
                    for record in yield_records:
                        yield record
                    yield_records.clear()
                    if completed and is_predecessor and predecessor_close is None:
                        fail(
                            "PLANNED_ROTATION_PREDECESSOR_FAILED",
                            "predecessor ended without generation-close evidence",
                        )
                    if completed and not is_predecessor and successor_close is None:
                        fail(
                            "PLANNED_ROTATION_SUCCESSOR_FAILED",
                            "successor ended without generation-close evidence",
                        )
                if predecessor_close is not None and successor_close is not None:
                    break
                time.sleep(min(config.receive_poll_seconds, 0.01))

            for record in successor_records[replayed_records:]:
                if isinstance(record, BinancePublicMarketEvent):
                    key = (record.source_sequence_scope, record.source_event_key)
                    if key in duplicate_keys:
                        continue
                    if replay_timing_failure(record) is not None:
                        continue
                yield self._with_generation_continuity(record, "gap")
            if successor_close is not None:
                yield self._with_generation_continuity(successor_close, "gap")
            if successor_start is not None:
                yield BinanceConnectorIncident(
                    generation_identity=successor_start.generation.source_identity,
                    incident=MarketIncident(failure_kind, failure_detail, None),
                    fatal=True,
                )
            if predecessor_close is not None and not predecessor_emitted:
                yield predecessor_close
            elif predecessor_close is None:
                stop_retries = True
                yield BinanceConnectorIncident(
                    generation_identity=predecessor_start.generation.source_identity,
                    incident=MarketIncident(
                        "PLANNED_ROTATION_CLEANUP_INCOMPLETE",
                        "a generation did not close within the bounded cleanup window",
                        None,
                    ),
                    fatal=True,
                )
            if successor_close is not None and self._reconnect_must_stop(
                successor_close.generation.closure_reason
            ):
                stop_retries = True
            return _PlannedRotationOutcome(
                accepted=False,
                successor=None,
                successor_start=None,
                predecessor_closed=predecessor_close,
                post_handoff_continuity=None,
                stop_retries=stop_retries,
                successor_rotation_pending=False,
            )
        except GeneratorExit:
            consumer_abandoned = True
            raise
        finally:
            if consumer_abandoned:
                predecessor_worker.abandon()
                successor_worker.abandon()
            if predecessor_close is None:
                predecessor_worker.cancel()
            predecessor_worker.join(
                timeout=config.close_timeout_seconds + config.receive_poll_seconds
            )
            if not successor_handed_off:
                if successor_close is None:
                    successor_worker.cancel()
                successor_worker.join(
                    timeout=config.connection_timeout_seconds + config.close_timeout_seconds
                )
            predecessor_worker.ensure_stopped()
            if not successor_handed_off:
                successor_worker.ensure_stopped()

    def _records_one_generation(
        self,
        *,
        predecessor: MarketDataGeneration | None,
        stop_event: threading.Event | None,
        cancel_event: threading.Event,
        rotation_control: _RotationHandoff,
        rotation_armed: threading.Event,
    ) -> Iterator[
        BinanceConnectorRecord
        | _PlannedRotationRequested
        | _GenerationConnectionReady
        | _GenerationMarketEvent
    ]:
        config = self.config
        started_at = self._wall_clock()
        started_monotonic = self._monotonic()
        source_identity = self._generation_identity_factory()
        if not source_identity:
            raise ValueError("generation identity factory returned an empty identity")
        if predecessor and source_identity == predecessor.source_identity:
            raise ValueError("a reconnect must use a new generation identity")
        initial = MarketDataGeneration(
            schema_version="market-data-generation/v1",
            source_name=config.generation_source_name,
            endpoint=config.websocket_endpoint,
            subscriptions=config.stream_names,
            source_identity=source_identity,
            predecessor_identity=predecessor.source_identity if predecessor else None,
            continuity="gap" if predecessor else "new",
            closure_reason=None,
            started_at=started_at,
            ended_at=None,
        )
        yield BinanceGenerationStarted(initial)

        capture_stats = _GenerationCaptureStats()
        tracker = _StreamSequenceTracker(config.max_dedupe_entries)
        bootstrap_frames: deque[_ReceivedFrame] = deque()
        fatal = False
        closure_reason = "WEBSOCKET_CLOSED"
        depth_decision = DepthDecision.FAIL
        rotation_pending = False
        rotation_draining = False
        rotation_armed_at = started_monotonic if rotation_armed.is_set() else None
        session: BinancePublicWebSocketSession | None = None
        buffer: _FrameBuffer | None = None
        reader_stop = threading.Event()
        reader: threading.Thread | None = None

        def incident(kind: str, detail: str, event_identity: str | None = None) -> None:
            capture_stats.incidents += 1
            yield_record = BinanceConnectorIncident(
                generation_identity=source_identity,
                incident=MarketIncident(kind, detail, event_identity),
                fatal=fatal,
            )
            pending_records.append(yield_record)

        pending_records: list[BinanceConnectorIncident] = []
        try:
            try:
                session = self._websocket_transport.connect(
                    config.websocket_url,
                    config=config,
                )
            except BinancePublicTransportError as exc:
                fatal = True
                if exc.status_code == 418:
                    closure_reason = "WEBSOCKET_BAN"
                elif exc.status_code == 429:
                    closure_reason = "WEBSOCKET_RATE_LIMIT"
                else:
                    closure_reason = "CONNECT_FAILED"
                incident(closure_reason, str(exc))
            except Exception as exc:
                fatal = True
                closure_reason = "CONNECT_FAILED"
                incident("CONNECT_FAILED", type(exc).__name__)
            else:
                ready_order = self._next_arrival_order()
                yield _GenerationConnectionReady(
                    source_identity,
                    ready_order,
                )
                buffer = _FrameBuffer(
                    max_frames=config.max_buffered_frames,
                    max_bytes=config.max_buffered_bytes,
                    max_message_bytes=config.max_message_bytes,
                )
                reader = threading.Thread(
                    target=_receive_frames,
                    kwargs={
                        "session": session,
                        "buffer": buffer,
                        "config": config,
                        "stop_event": reader_stop,
                        "wall_clock": self._wall_clock,
                        "monotonic_clock": self._monotonic,
                        "arrival_order_clock": self._next_arrival_order,
                        "diagnostic_observer": self._diagnostic_observer,
                    },
                    name=f"binance-public-{config.symbol}",
                    daemon=True,
                )

                def start_reader() -> None:
                    if reader is not None and reader.ident is None:
                        reader.start()

                try:
                    bootstrap = self._bootstrap_depth(
                        buffer,
                        source_identity,
                        cancel_event=cancel_event,
                        tracker=tracker,
                        capture_stats=capture_stats,
                        start_reader=start_reader,
                    )
                    while True:
                        try:
                            bootstrap_record = next(bootstrap)
                        except StopIteration as completed:
                            snapshot, replay_frames = completed.value
                            bootstrap_frames.extend(replay_frames)
                            break
                        yield bootstrap_record
                except _FrameQueueError as exc:
                    fatal = True
                    closure_reason = exc.failure.kind
                    incident(exc.failure.kind, exc.failure.detail)
                except _DepthBootstrapError as exc:
                    closure_reason = exc.kind
                    if exc.kind != "STOP_REQUESTED":
                        fatal = True
                        incident(
                            "STALE_MARKET_EVENT" if exc.kind == "STALE_EVENT" else exc.kind,
                            exc.detail,
                            exc.event_identity,
                        )
                except (BinancePublicProtocolError, BinancePublicTransportError) as exc:
                    fatal = True
                    if isinstance(exc, BinancePublicTransportError):
                        if exc.status_code == 418:
                            closure_reason = "DEPTH_REST_BAN"
                        elif exc.status_code == 429:
                            closure_reason = "DEPTH_REST_RATE_LIMIT"
                        elif exc.status_code is None:
                            closure_reason = "DEPTH_TRANSPORT_ERROR"
                        else:
                            closure_reason = "DEPTH_HTTP_ERROR"
                    else:
                        closure_reason = "DEPTH_SNAPSHOT_INVALID"
                    incident(closure_reason, str(exc))
                else:
                    depth_decision = DepthDecision.ACCEPT
                    capture_stats.source_bytes_retained += len(
                        snapshot.source_payload.encode("utf-8")
                    )
                    yield BinanceDepthSnapshotRecord(
                        generation_identity=source_identity,
                        snapshot=snapshot,
                        bridge_status=DepthDecision.ACCEPT,
                    )
                    last_depth_update_id = snapshot.last_update_id
                    depth_bridged = False
                    while True:
                        if cancel_event.is_set() or (
                            stop_event is not None and stop_event.is_set()
                        ):
                            closure_reason = "STOP_REQUESTED"
                            break
                        if rotation_pending and rotation_control.decided.is_set():
                            if rotation_control.accepted:
                                rotation_draining = True
                                closure_reason = "PLANNED_ROTATED"
                                depth_decision = DepthDecision.ACCEPT
                                reader_stop.set()
                            else:
                                fatal = True
                                depth_decision = DepthDecision.FAIL
                                closure_reason = "PLANNED_ROTATION_FAILED"
                                incident(
                                    rotation_control.failure_kind
                                    or "PLANNED_ROTATION_OVERLAP_FAILED",
                                    rotation_control.failure_detail
                                    or "planned rotation continuity was not proven",
                                )
                                while pending_records:
                                    yield pending_records.pop(0)
                                break
                        if not rotation_pending and rotation_armed.is_set():
                            if rotation_armed_at is None:
                                rotation_armed_at = self._monotonic()
                            elapsed = self._monotonic() - rotation_armed_at
                            if elapsed >= config.connection_lifetime_seconds:
                                rotation_pending = True
                                yield _PlannedRotationRequested(
                                    source_identity,
                                    self._monotonic() + config.rotation_overlap_timeout_seconds,
                                )
                                continue
                        else:
                            elapsed = 0.0
                        if not pending_records:
                            timeout = min(
                                config.receive_poll_seconds,
                                max(0.001, config.connection_lifetime_seconds - elapsed),
                            )
                            try:
                                frame: _ReceivedFrame | None
                                if bootstrap_frames:
                                    frame = bootstrap_frames.popleft()
                                    buffer.release_held(frame)
                                else:
                                    frame = buffer.pop(timeout)
                            except _FrameQueueError as exc:
                                fatal = True
                                depth_decision = DepthDecision.FAIL
                                closure_reason = exc.failure.kind
                                incident(exc.failure.kind, exc.failure.detail)
                                frame = None
                        else:
                            frame = None
                        while pending_records:
                            yield pending_records.pop(0)
                        if fatal:
                            break
                        if frame is None:
                            if buffer.is_closed():
                                if rotation_draining:
                                    break
                                fatal = True
                                depth_decision = DepthDecision.FAIL
                                closure_reason = "WEBSOCKET_DISCONNECTED"
                                incident("WEBSOCKET_DISCONNECTED", "source connection ended")
                                while pending_records:
                                    yield pending_records.pop(0)
                                break
                            continue

                        age_seconds = self._monotonic() - frame.received_monotonic
                        limit_seconds = _frame_queue_age_limit(frame.raw_message, config)
                        _emit_frame_delivery_diagnostic(
                            self._diagnostic_observer,
                            frame=frame,
                            buffer=buffer,
                            config=config,
                            age_seconds=age_seconds,
                            limit_seconds=limit_seconds,
                            stale=age_seconds > limit_seconds,
                        )
                        capture_stats.maximum_queue_age_milliseconds = max(
                            capture_stats.maximum_queue_age_milliseconds,
                            max(0, int(age_seconds * 1000)),
                        )
                        if age_seconds < 0:
                            fatal = True
                            depth_decision = DepthDecision.FAIL
                            closure_reason = "CLOCK_REGRESSION"
                            incident("CLOCK_REGRESSION", "monotonic receive clock moved backward")
                            while pending_records:
                                yield pending_records.pop(0)
                            break
                        if age_seconds > limit_seconds:
                            fatal = True
                            depth_decision = DepthDecision.FAIL
                            closure_reason = "STALE_EVENT"
                            incident(
                                "STALE_MARKET_EVENT",
                                _stale_frame_diagnostic(
                                    frame,
                                    age_seconds=age_seconds,
                                    config=config,
                                    limit_seconds=limit_seconds,
                                    phase="market_stream_delivery",
                                ),
                                frame.payload_sha256,
                            )
                            while pending_records:
                                yield pending_records.pop(0)
                            break
                        try:
                            stream_name, data = _inspect_combined_message(
                                frame.raw_message,
                                config=config,
                            )
                        except BinancePublicProtocolError as exc:
                            fatal = True
                            depth_decision = DepthDecision.FAIL
                            closure_reason = "MALFORMED_FRAME"
                            incident("MALFORMED_FRAME", str(exc), frame.payload_sha256)
                            while pending_records:
                                yield pending_records.pop(0)
                            break
                        if stream_name == "!serverShutdown":
                            fatal = True
                            depth_decision = DepthDecision.FAIL
                            closure_reason = "SERVER_SHUTDOWN"
                            incident(
                                "SERVER_SHUTDOWN",
                                f"Binance announced shutdown at {data.get('T')}",
                                frame.payload_sha256,
                            )
                            while pending_records:
                                yield pending_records.pop(0)
                            break
                        try:
                            event = normalize_binance_public_message(
                                frame.raw_message,
                                config=config,
                                received_time=frame.received_time,
                                generation_identity=source_identity,
                            )
                        except BinanceSourceTimeError as exc:
                            fatal = True
                            depth_decision = DepthDecision.FAIL
                            closure_reason = exc.kind
                            incident(exc.kind, str(exc), frame.payload_sha256)
                            while pending_records:
                                yield pending_records.pop(0)
                            break
                        except BinancePublicProtocolError as exc:
                            fatal = True
                            depth_decision = DepthDecision.FAIL
                            closure_reason = "MALFORMED_FRAME"
                            incident("MALFORMED_FRAME", str(exc), frame.payload_sha256)
                            while pending_records:
                                yield pending_records.pop(0)
                            break

                        if event is None:
                            # The connector may receive in-progress kline
                            # updates, but only a closed candle is a market
                            # event eligible for adaptation evidence.
                            continue

                        if (
                            event.kind is MarketEventKind.DEPTH_DIFF
                            and event.depth_update_range
                            and not depth_bridged
                            and event.depth_update_range[1] <= snapshot.last_update_id
                        ):
                            incident(
                                "STALE_DEPTH_BEFORE_SNAPSHOT",
                                f"update {event.depth_update_range[1]} is covered by snapshot "
                                f"{snapshot.last_update_id}",
                                event.source_event_key,
                            )
                            while pending_records:
                                yield pending_records.pop(0)
                            continue

                        disposition = tracker.classify(event)
                        if disposition == "DUPLICATE":
                            capture_stats.deduplicated_events += 1
                            incident(
                                "DUPLICATE_SOURCE_EVENT",
                                "identical source identity and content already retained",
                                event.source_event_key,
                            )
                            while pending_records:
                                yield pending_records.pop(0)
                            continue
                        if disposition in {"CONFLICT", "OUT_OF_ORDER"}:
                            fatal = True
                            depth_decision = DepthDecision.FAIL
                            if disposition == "CONFLICT":
                                closure_reason = "CONFLICTING_SOURCE_EVENT"
                            elif event.kind is MarketEventKind.DEPTH_DIFF:
                                closure_reason = "DEPTH_SEQUENCE_REGRESSION"
                            else:
                                closure_reason = "OUT_OF_ORDER_SOURCE_EVENT"
                            incident(
                                closure_reason,
                                f"{event.source_sequence_scope} sequence "
                                f"{event.source_sequence} is {disposition.lower()}",
                                event.source_event_key,
                            )
                            while pending_records:
                                yield pending_records.pop(0)
                            break

                        if event.kind is MarketEventKind.DEPTH_DIFF and event.depth_update_range:
                            first_update_id, final_update_id = event.depth_update_range
                            if not depth_bridged and final_update_id <= snapshot.last_update_id:
                                incident(
                                    "STALE_DEPTH_BEFORE_SNAPSHOT",
                                    f"update {final_update_id} is covered by snapshot "
                                    f"{snapshot.last_update_id}",
                                    event.source_event_key,
                                )
                                while pending_records:
                                    yield pending_records.pop(0)
                                continue
                            if not depth_bridged:
                                if not (
                                    first_update_id
                                    <= snapshot.last_update_id + 1
                                    <= final_update_id
                                ):
                                    fatal = True
                                    depth_decision = DepthDecision.FAIL
                                    closure_reason = "DEPTH_BRIDGE_INVALID"
                                    incident(
                                        "DEPTH_BRIDGE_INVALID",
                                        "first post-snapshot update does not cover "
                                        "lastUpdateId + 1",
                                        event.source_event_key,
                                    )
                                    while pending_records:
                                        yield pending_records.pop(0)
                                    break
                                depth_bridged = True
                            elif final_update_id <= last_depth_update_id:
                                fatal = True
                                depth_decision = DepthDecision.FAIL
                                closure_reason = "DEPTH_SEQUENCE_REGRESSION"
                                incident(
                                    "DEPTH_SEQUENCE_REGRESSION",
                                    f"depth update {final_update_id} did not advance "
                                    f"past {last_depth_update_id}",
                                    event.source_event_key,
                                )
                                while pending_records:
                                    yield pending_records.pop(0)
                                break
                            elif (
                                first_update_id > last_depth_update_id + 1
                                and not (
                                    config.aggregate_trade_stream_enabled
                                    and config.max_depth_snapshot_recoveries > 0
                                )
                            ):
                                fatal = True
                                depth_decision = DepthDecision.FAIL
                                closure_reason = "DEPTH_SEQUENCE_GAP"
                                incident(
                                    "DEPTH_SEQUENCE_GAP",
                                    f"depth update begins at {first_update_id}; expected "
                                    f"at or before {last_depth_update_id + 1}",
                                    event.source_event_key,
                                )
                                while pending_records:
                                    yield pending_records.pop(0)
                                break
                            elif (
                                not (
                                    config.aggregate_trade_stream_enabled
                                    and config.max_depth_snapshot_recoveries > 0
                                )
                                and not (
                                    first_update_id
                                    <= last_depth_update_id + 1
                                    <= final_update_id
                                )
                            ):
                                fatal = True
                                depth_decision = DepthDecision.FAIL
                                closure_reason = "DEPTH_SEQUENCE_AMBIGUOUS"
                                incident(
                                    "DEPTH_SEQUENCE_AMBIGUOUS",
                                    "depth update does not cover the next required sequence",
                                    event.source_event_key,
                                )
                                while pending_records:
                                    yield pending_records.pop(0)
                                break

                        tracker.remember(event)
                        if event.kind is MarketEventKind.DEPTH_DIFF:
                            last_depth_update_id = event.source_sequence
                        capture_stats.retained_events += 1
                        capture_stats.source_bytes_retained += frame.byte_count
                        yield _GenerationMarketEvent(
                            event,
                            frame.arrival_order,
                            frame.received_monotonic,
                        )
                if not fatal and closure_reason == "WEBSOCKET_CLOSED":
                    fatal = True
                    depth_decision = DepthDecision.FAIL
                    closure_reason = "WEBSOCKET_DISCONNECTED"
                    incident("WEBSOCKET_DISCONNECTED", "source connection ended")
        finally:
            if buffer is not None:
                while bootstrap_frames:
                    buffer.release_held(bootstrap_frames.popleft())
            reader_stop.set()
            close_error: str | None = None
            if session is not None:
                try:
                    session.close()
                except Exception as exc:
                    close_error = type(exc).__name__
            reader_shutdown_timed_out = False
            if reader is not None and reader.ident is not None:
                reader.join(timeout=config.close_timeout_seconds)
                reader_shutdown_timed_out = reader.is_alive()
            if close_error is not None:
                if not fatal:
                    fatal = True
                    depth_decision = DepthDecision.FAIL
                    closure_reason = "SOCKET_CLOSE_FAILED"
                else:
                    depth_decision = DepthDecision.FAIL
                incident("SOCKET_CLOSE_FAILED", f"WebSocket close raised {close_error}")
            if reader_shutdown_timed_out:
                if not fatal:
                    fatal = True
                    depth_decision = DepthDecision.FAIL
                    closure_reason = "READER_SHUTDOWN_TIMEOUT"
                else:
                    depth_decision = DepthDecision.FAIL
                incident(
                    "READER_SHUTDOWN_TIMEOUT",
                    f"reader thread did not stop within {config.close_timeout_seconds:.3f}s",
                )
        while pending_records:
            yield pending_records.pop(0)
        if buffer is None:
            observed_frames = maximum_buffered_frames = maximum_buffered_bytes = 0
        else:
            (
                observed_frames,
                maximum_buffered_frames,
                maximum_buffered_bytes,
                _,
                _,
            ) = buffer.stats()
        ended_at = self._wall_clock()
        final_generation = MarketDataGeneration(
            schema_version=initial.schema_version,
            source_name=initial.source_name,
            endpoint=initial.endpoint,
            subscriptions=initial.subscriptions,
            source_identity=initial.source_identity,
            predecessor_identity=initial.predecessor_identity,
            continuity="gap" if fatal or predecessor else "new",
            closure_reason=closure_reason,
            started_at=initial.started_at,
            ended_at=ended_at,
        )
        quality = (
            CaptureQuality.FAILED
            if fatal or depth_decision is DepthDecision.FAIL
            else CaptureQuality.DEGRADED
            if capture_stats.incidents or predecessor
            else CaptureQuality.HEALTHY
        )
        yield BinanceGenerationClosed(
            generation=final_generation,
            depth_decision=depth_decision,
            quality=quality,
            metrics=BinanceCaptureMetrics(
                observed_frames=observed_frames,
                retained_events=capture_stats.retained_events,
                deduplicated_events=capture_stats.deduplicated_events,
                anomalies=capture_stats.incidents,
                source_bytes_retained=capture_stats.source_bytes_retained,
                maximum_buffered_frames=maximum_buffered_frames,
                maximum_buffered_bytes=maximum_buffered_bytes,
                maximum_queue_age_milliseconds=(capture_stats.maximum_queue_age_milliseconds),
                snapshot_covered_depth_frames=capture_stats.snapshot_covered_depth_frames,
            ),
        )

    def _bootstrap_depth(
        self,
        buffer: _FrameBuffer,
        generation_identity: str,
        *,
        cancel_event: threading.Event,
        tracker: _StreamSequenceTracker,
        capture_stats: _GenerationCaptureStats,
        start_reader: Callable[[], None],
    ) -> Generator[
        _GenerationMarketEvent | BinanceConnectorIncident,
        None,
        tuple[BinanceDepthSnapshot, tuple[_ReceivedFrame, ...]],
    ]:
        config = self.config
        depth_frames: deque[_ReceivedFrame] = deque()
        deferred_frames: deque[_ReceivedFrame] = deque()
        bootstrap_replay_transferred = False
        bootstrap_timing: dict[str, int | float] = {}

        def pump_one(
            timeout_seconds: float,
        ) -> _GenerationMarketEvent | BinanceConnectorIncident | None:
            frame = buffer.pop(timeout_seconds, hold_for_replay=True)
            if frame is None:
                return None
            keep_for_replay = False
            held_for_replay = True
            try:
                age_seconds = self._monotonic() - frame.received_monotonic
                limit_seconds = _frame_queue_age_limit(frame.raw_message, config)
                _emit_frame_delivery_diagnostic(
                    self._diagnostic_observer,
                    frame=frame,
                    buffer=buffer,
                    config=config,
                    age_seconds=age_seconds,
                    limit_seconds=limit_seconds,
                    stale=age_seconds > limit_seconds,
                )
                capture_stats.maximum_queue_age_milliseconds = max(
                    capture_stats.maximum_queue_age_milliseconds,
                    max(0, int(age_seconds * 1000)),
                )
                if age_seconds < 0:
                    raise _DepthBootstrapError(
                        "CLOCK_REGRESSION",
                        "monotonic receive clock moved backward during depth bootstrap",
                    )
                try:
                    stream_name, data = _inspect_combined_message(
                        frame.raw_message,
                        config=config,
                    )
                except BinancePublicProtocolError as exc:
                    raise _DepthBootstrapError("MALFORMED_FRAME", str(exc)) from exc
                if stream_name == "!serverShutdown":
                    raise _DepthBootstrapError(
                        "SERVER_SHUTDOWN",
                        f"Binance announced shutdown at {data.get('T')}",
                    )
                if stream_name == config.depth_stream_name:
                    try:
                        first_update_id = _required_int(data, "U")
                        final_update_id = _required_int(data, "u")
                    except BinancePublicProtocolError as exc:
                        raise _DepthBootstrapError("MALFORMED_FRAME", str(exc)) from exc
                    if first_update_id > final_update_id:
                        raise _DepthBootstrapError(
                            "MALFORMED_FRAME",
                            "depth update range is inverted",
                        )
                    depth_frames.append(frame)
                    keep_for_replay = True
                    return None

                if age_seconds > limit_seconds:
                    raise _DepthBootstrapError(
                        "STALE_EVENT",
                        _stale_frame_diagnostic(
                            frame,
                            age_seconds=age_seconds,
                            config=config,
                            limit_seconds=limit_seconds,
                            phase="depth_bootstrap",
                            stream_name=stream_name,
                        ),
                        event_identity=frame.payload_sha256,
                    )
                try:
                    event = normalize_binance_public_message(
                        frame.raw_message,
                        config=config,
                        received_time=frame.received_time,
                        generation_identity=generation_identity,
                    )
                except BinanceSourceTimeError as exc:
                    raise _DepthBootstrapError(exc.kind, str(exc)) from exc
                except BinancePublicProtocolError as exc:
                    raise _DepthBootstrapError("MALFORMED_FRAME", str(exc)) from exc
                if event is None:
                    buffer.release_held(frame)
                    held_for_replay = False
                    return None
                if event.kind is MarketEventKind.KLINE:
                    deferred_frames.append(frame)
                    keep_for_replay = True
                    return None

                buffer.release_held(frame)
                held_for_replay = False

                disposition = tracker.classify(event)
                if disposition == "DUPLICATE":
                    capture_stats.deduplicated_events += 1
                    capture_stats.incidents += 1
                    return BinanceConnectorIncident(
                        generation_identity=generation_identity,
                        incident=MarketIncident(
                            "DUPLICATE_SOURCE_EVENT",
                            "identical source identity and content already retained",
                            event.source_event_key,
                        ),
                        fatal=False,
                    )
                if disposition in {"CONFLICT", "OUT_OF_ORDER"}:
                    if disposition == "CONFLICT":
                        kind = "CONFLICTING_SOURCE_EVENT"
                    else:
                        kind = "OUT_OF_ORDER_SOURCE_EVENT"
                    raise _DepthBootstrapError(
                        kind,
                        f"{event.source_sequence_scope} sequence {event.source_sequence} "
                        f"is {disposition.lower()}",
                    )

                tracker.remember(event)
                capture_stats.retained_events += 1
                capture_stats.source_bytes_retained += frame.byte_count
                return _GenerationMarketEvent(
                    event,
                    frame.arrival_order,
                    frame.received_monotonic,
                )
            finally:
                if held_for_replay and not keep_for_replay:
                    buffer.release_held(frame)

        def bridge_state(snapshot: BinanceDepthSnapshot) -> tuple[str, int | None]:
            next_update_id = snapshot.last_update_id + 1
            for index, frame in enumerate(depth_frames):
                try:
                    stream_name, data = _inspect_combined_message(
                        frame.raw_message,
                        config=config,
                    )
                    first_update_id = _required_int(data, "U")
                    final_update_id = _required_int(data, "u")
                except BinancePublicProtocolError as exc:
                    raise _DepthBootstrapError("MALFORMED_FRAME", str(exc)) from exc
                if stream_name != config.depth_stream_name:
                    raise _DepthBootstrapError(
                        "MALFORMED_FRAME",
                        "non-depth frame was retained during depth bootstrap",
                    )
                age_seconds = self._monotonic() - frame.received_monotonic
                capture_stats.maximum_queue_age_milliseconds = max(
                    capture_stats.maximum_queue_age_milliseconds,
                    max(0, int(age_seconds * 1000)),
                )
                if age_seconds < 0:
                    raise _DepthBootstrapError(
                        "CLOCK_REGRESSION",
                        "monotonic receive clock moved backward during depth bootstrap",
                    )
                if final_update_id <= snapshot.last_update_id:
                    # The verified snapshot has already incorporated this
                    # range. It will be discarded, never used to bridge or
                    # update the executable book.
                    continue
                if age_seconds > config.max_event_age_seconds:
                    raise _DepthBootstrapError(
                        "STALE_EVENT",
                        _stale_frame_diagnostic(
                            frame,
                            age_seconds=age_seconds,
                            config=config,
                            limit_seconds=config.max_event_age_seconds,
                            phase="depth_snapshot_bridge",
                            stream_name=stream_name,
                            extra=(
                                f"snapshot_last_update_id={snapshot.last_update_id}; "
                                f"next_expected_update_id={snapshot.last_update_id + 1}; "
                                f"frames_buffered_at_snapshot_return={bootstrap_timing.get('frames_at_snapshot_return', 'unavailable')}; "
                                f"reader_frames_observed_at_snapshot_return={bootstrap_timing.get('reader_frames_observed', 'unavailable')}; "
                                f"max_event_age_ms={int(config.max_event_age_seconds * 1000)}; "
                                f"deferred_stream_frame_count={len(deferred_frames)}; "
                                f"frame_first_update_id={first_update_id}; "
                                f"frame_final_update_id={final_update_id}; "
                                f"frame_index={index}; "
                                "covered_by_snapshot=false; "
                                f"buffered_depth_frame_count={len(depth_frames)}; "
                                f"snapshot_request_ms={bootstrap_timing.get('snapshot_request_ms', 'unavailable')}; "
                                f"snapshot_attempt={bootstrap_timing.get('attempt', 'unavailable')}; "
                                f"queue_capacity_frames={config.max_buffered_frames}; "
                                f"reader_started_to_failure_ms={int((self._monotonic() - bootstrap_timing['reader_started_at']) * 1000) if 'reader_started_at' in bootstrap_timing else 'unavailable'}"
                            ),
                        ),
                        event_identity=frame.payload_sha256,
                    )
                try:
                    _validate_exchange_timestamps(
                        data,
                        stream_name=stream_name,
                        received_time=frame.received_time,
                        config=config,
                    )
                except BinanceSourceTimeError as exc:
                    raise _DepthBootstrapError(exc.kind, str(exc)) from exc
                if first_update_id > next_update_id:
                    return "GAP", None
                if first_update_id <= next_update_id <= final_update_id:
                    return "BRIDGED", index
                raise _DepthBootstrapError(
                    "DEPTH_BRIDGE_AMBIGUOUS",
                    "buffered depth update cannot bridge the public REST snapshot",
                )
            return "WAIT", None

        def bridge_timeout_detail(snapshot: BinanceDepthSnapshot) -> str:
            observed_ranges: list[tuple[int, int]] = []
            malformed_frame_count = 0
            for frame in depth_frames:
                try:
                    _stream_name, data = _inspect_combined_message(
                        frame.raw_message,
                        config=config,
                    )
                    first_update_id = _required_int(data, "U")
                    final_update_id = _required_int(data, "u")
                except BinancePublicProtocolError:
                    malformed_frame_count += 1
                    continue
                if first_update_id <= final_update_id:
                    observed_ranges.append((first_update_id, final_update_id))

            max_reported_ranges = 8
            if len(observed_ranges) <= max_reported_ranges:
                reported_ranges = observed_ranges
            else:
                reported_ranges = [*observed_ranges[:4], *observed_ranges[-4:]]
            ranges_text = ",".join(
                f"{first_update_id}-{final_update_id}"
                for first_update_id, final_update_id in reported_ranges
            )
            omitted_range_count = len(observed_ranges) - len(reported_ranges)
            now = self._monotonic()
            ages_ms = [int((now - frame.received_monotonic) * 1000) for frame in depth_frames]
            bridge_started_at = bootstrap_timing.get("bridge_started_at")
            return (
                "no valid depth snapshot bridge arrived before the deadline; "
                f"depth_stream={config.depth_stream_name}; "
                f"bridge_timeout_ms={int(config.depth_bridge_timeout_seconds * 1000)}; "
                f"bridge_elapsed_ms={int((now - bridge_started_at) * 1000) if bridge_started_at is not None else 'unavailable'}; "
                f"snapshot_request_ms={bootstrap_timing.get('snapshot_request_ms', 'unavailable')}; "
                f"snapshot_attempt={bootstrap_timing.get('attempt', 'unavailable')}; "
                f"frames_buffered_at_snapshot_return={bootstrap_timing.get('frames_at_snapshot_return', 'unavailable')}; "
                f"reader_frames_observed_at_snapshot_return={bootstrap_timing.get('reader_frames_observed', 'unavailable')}; "
                f"queue_capacity_frames={config.max_buffered_frames}; "
                f"max_event_age_ms={int(config.max_event_age_seconds * 1000)}; "
                f"frame_residence_ms_min={min(ages_ms) if ages_ms else 'none'}; "
                f"frame_residence_ms_max={max(ages_ms) if ages_ms else 'none'}; "
                f"snapshot_last_update_id={snapshot.last_update_id}; "
                f"next_expected_update_id={snapshot.last_update_id + 1}; "
                f"buffered_depth_frame_count={len(depth_frames)}; "
                f"deferred_stream_frame_count={len(deferred_frames)}; "
                f"valid_depth_range_count={len(observed_ranges)}; "
                f"malformed_depth_frame_count={malformed_frame_count}; "
                f"observed_update_ranges=[{ranges_text}]; "
                f"omitted_depth_range_count={omitted_range_count}"
            )

        try:
            with ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix=f"binance-depth-snapshot-{config.symbol.lower()}",
            ) as executor:
                for attempt in range(config.max_snapshot_attempts):
                    if cancel_event.is_set():
                        raise _DepthBootstrapError(
                            "STOP_REQUESTED",
                            "generation was cancelled during depth snapshot bootstrap",
                        )
                    bootstrap_timing["attempt"] = attempt + 1
                    request_started_at = self._monotonic()
                    snapshot_future = executor.submit(
                        self._depth_rest_transport.get_depth_snapshot,
                        symbol=config.symbol,
                        limit=config.depth_snapshot_limit,
                        timeout_seconds=config.connection_timeout_seconds,
                        max_response_bytes=config.max_snapshot_bytes,
                    )
                    start_reader()
                    bootstrap_timing["reader_started_at"] = self._monotonic()
                    snapshot_deadline = self._monotonic() + config.connection_timeout_seconds
                    while not snapshot_future.done():
                        if cancel_event.is_set():
                            snapshot_future.cancel()
                            raise _DepthBootstrapError(
                                "STOP_REQUESTED",
                                "generation was cancelled during depth snapshot bootstrap",
                            )
                        remaining = snapshot_deadline - self._monotonic()
                        if remaining <= 0:
                            snapshot_future.cancel()
                            raise _DepthBootstrapError(
                                "DEPTH_SNAPSHOT_TIMEOUT",
                                "depth REST snapshot exceeded its configured deadline",
                            )
                        try:
                            record = pump_one(min(config.receive_poll_seconds, remaining))
                        except _FrameQueueError:
                            snapshot_future.cancel()
                            raise
                        if record is not None:
                            yield record
                        elif (
                            buffer.is_closed()
                            and not buffer.has_queued_frames()
                            and not snapshot_future.done()
                        ):
                            if not depth_frames:
                                snapshot_future.cancel()
                                raise _DepthBootstrapError(
                                    "DEPTH_BRIDGE_UNAVAILABLE",
                                    "WebSocket ended before any depth update arrived",
                                )
                            try:
                                snapshot_future.result(
                                    timeout=min(config.receive_poll_seconds, remaining)
                                )
                            except TimeoutError:
                                pass

                    response = snapshot_future.result()
                    bootstrap_timing["snapshot_request_ms"] = int(
                        (self._monotonic() - request_started_at) * 1000
                    )
                    bootstrap_timing["frames_at_snapshot_return"] = len(depth_frames)
                    bootstrap_timing["reader_frames_observed"] = buffer.stats()[0]
                    snapshot = parse_binance_depth_snapshot(
                        response,
                        symbol=config.symbol,
                        limit=config.depth_snapshot_limit,
                        max_response_bytes=config.max_snapshot_bytes,
                        received_time=self._wall_clock(),
                    )
                    _emit_market_diagnostic(
                        self._diagnostic_observer,
                        "depth_snapshot_complete",
                        attempt=int(bootstrap_timing["attempt"]),
                        snapshot_request_ms=int(bootstrap_timing["snapshot_request_ms"]),
                        reader_observed_frames=int(bootstrap_timing["reader_frames_observed"]),
                        buffered_depth_frames=len(depth_frames),
                        raw_queue_peak_frames=buffer.stats()[1],
                    )
                    bridge_deadline = self._monotonic() + config.depth_bridge_timeout_seconds
                    bootstrap_timing["bridge_started_at"] = self._monotonic()
                    while True:
                        if cancel_event.is_set():
                            raise _DepthBootstrapError(
                                "STOP_REQUESTED",
                                "generation was cancelled during depth snapshot bootstrap",
                            )
                        state, bridge_index = bridge_state(snapshot)
                        if state == "BRIDGED":
                            assert bridge_index is not None
                            bridge_started_at = bootstrap_timing.get("bridge_started_at")
                            bridge_elapsed_ms = (
                                max(0, int((self._monotonic() - bridge_started_at) * 1000))
                                if isinstance(bridge_started_at, float)
                                else 0
                            )
                            _emit_market_diagnostic(
                                self._diagnostic_observer,
                                "depth_bridge_complete",
                                bridge_elapsed_ms=bridge_elapsed_ms,
                                buffered_depth_frames=len(depth_frames),
                                valid_depth_ranges=bridge_index + 1,
                            )
                            for _ in range(bridge_index):
                                covered_frame = depth_frames.popleft()
                                buffer.release_held(covered_frame)
                                capture_stats.snapshot_covered_depth_frames += 1
                            bootstrap_replay_transferred = True
                            replay_frames = sorted(
                                (*depth_frames, *deferred_frames),
                                key=lambda frame: frame.arrival_order,
                            )
                            return snapshot, tuple(replay_frames)
                        if state == "GAP":
                            if attempt + 1 >= config.max_snapshot_attempts:
                                raise _DepthBootstrapError(
                                    "DEPTH_SNAPSHOT_STALE",
                                    "snapshot remained behind the first buffered depth update",
                                )
                            break
                        if buffer.is_closed() and not buffer.has_queued_frames():
                            raise _DepthBootstrapError(
                                "DEPTH_BRIDGE_UNAVAILABLE",
                                "WebSocket ended before a depth update bridged the snapshot",
                            )
                        remaining = bridge_deadline - self._monotonic()
                        if remaining <= 0:
                            bridge_started_at = bootstrap_timing.get("bridge_started_at")
                            _emit_market_diagnostic(
                                self._diagnostic_observer,
                                "depth_bridge_timeout",
                                bridge_elapsed_ms=(
                                    max(0, int((self._monotonic() - bridge_started_at) * 1000))
                                    if isinstance(bridge_started_at, float)
                                    else 0
                                ),
                                buffered_depth_frames=len(depth_frames),
                                reader_observed_frames=int(
                                    bootstrap_timing.get("reader_frames_observed", 0)
                                ),
                                raw_queue_peak_frames=buffer.stats()[1],
                            )
                            raise _DepthBootstrapError(
                                "DEPTH_BRIDGE_TIMEOUT",
                                bridge_timeout_detail(snapshot),
                            )
                        record = pump_one(min(config.receive_poll_seconds, remaining))
                        if record is not None:
                            yield record
        finally:
            if not bootstrap_replay_transferred:
                while depth_frames:
                    buffer.release_held(depth_frames.popleft())
                while deferred_frames:
                    buffer.release_held(deferred_frames.popleft())
        raise _DepthBootstrapError(
            "DEPTH_BRIDGE_UNAVAILABLE",
            f"could not establish depth bridge for generation {generation_identity}",
        )
