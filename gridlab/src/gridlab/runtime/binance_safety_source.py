"""Bounded public Binance clock and exchange-rule evidence acquisition.

This module contains no credentials and performs no requests unless the
collector is explicitly invoked. Evidence is source- and policy-bound; it does
not itself authorize an order or establish private-account state.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import cached_property
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

from gridlab.canonical._identity import content_identity
from gridlab.canonical.events import DomainTime
from gridlab.runtime.binance_public import (
    BINANCE_PUBLIC_REST_ENDPOINT,
    BinanceHttpResponse,
    BinancePublicProtocolError,
    BinancePublicTransportError,
    _RejectBinancePublicRestRedirect,
)

_TIME_PATH = "/api/v3/time"
_EXCHANGE_INFO_PATH = "/api/v3/exchangeInfo"
BINANCE_PUBLIC_SERVER_TIME_ENDPOINT = "https://api.binance.com/api/v3/time"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True)
class BinanceSafetySourcePolicyV1:
    timeout_seconds: float
    max_response_bytes: int
    max_clock_skew: timedelta
    max_observation_age: timedelta

    def __post_init__(self) -> None:
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("request timeout must be finite and positive")
        if type(self.max_response_bytes) is not int or self.max_response_bytes <= 0:
            raise ValueError("response byte limit must be positive")
        if self.max_clock_skew <= timedelta(0) or self.max_observation_age <= timedelta(0):
            raise ValueError("clock skew and observation age limits must be positive")

    @cached_property
    def identity(self) -> str:
        return content_identity("binance-safety-source-policy/v1", self)


class BinanceSafetyRestTransport(Protocol):
    def get(
        self, *, path: str, timeout_seconds: float, max_response_bytes: int
    ) -> BinanceHttpResponse: ...


class UrllibBinanceSafetyRestTransport:
    """Fixed-route, redirect-rejecting unauthenticated Binance safety transport."""

    def get(
        self, *, path: str, timeout_seconds: float, max_response_bytes: int
    ) -> BinanceHttpResponse:
        request_route = urlsplit(path)
        if (
            request_route.scheme
            or request_route.netloc
            or request_route.fragment
            or not (
                (request_route.path == _TIME_PATH and not request_route.query)
                or (
                    request_route.path == _EXCHANGE_INFO_PATH
                    and re.fullmatch(r"symbol=[A-Z0-9]{1,20}", request_route.query)
                )
            )
        ):
            raise ValueError("unsupported public safety endpoint")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or type(max_response_bytes) is not int
            or max_response_bytes <= 0
        ):
            raise ValueError("timeout and response byte limit must be positive")
        is_server_time = request_route.path == _TIME_PATH
        endpoint_name = "server time" if is_server_time else "exchange info"
        # Use the low-latency public time route only for clock evidence; all
        # symbol-rule reads remain on the market-data-only host.
        endpoint = (
            BINANCE_PUBLIC_SERVER_TIME_ENDPOINT
            if is_server_time
            else BINANCE_PUBLIC_REST_ENDPOINT + path
        )
        request = urllib.request.Request(
            endpoint,
            method="GET",
            headers={"Accept": "application/json"},
        )
        try:
            opener = urllib.request.build_opener(_RejectBinancePublicRestRedirect(endpoint_name))
            with opener.open(request, timeout=timeout_seconds) as response:
                body = response.read(max_response_bytes + 1)
                parsed = urlsplit(response.geturl())
                expected_netloc = "api.binance.com" if is_server_time else "data-api.binance.vision"
                if (
                    parsed.scheme != "https"
                    or parsed.netloc.lower() != expected_netloc
                    or parsed.path != request_route.path
                    or parsed.query != request_route.query
                    or parsed.fragment
                ):
                    raise BinancePublicTransportError(
                        "public safety endpoint escaped the fixed Binance route"
                    )
                return BinanceHttpResponse(
                    int(response.status), dict(response.headers.items()), body
                )
        except urllib.error.HTTPError as exc:
            return BinanceHttpResponse(
                int(exc.code), dict((exc.headers or {}).items()), exc.read(max_response_bytes + 1)
            )
        except (
            urllib.error.URLError,
            socket.timeout,
            TimeoutError,
            ConnectionError,
            OSError,
        ) as exc:
            raise BinancePublicTransportError(
                f"public Binance {endpoint_name} request failed"
            ) from exc


@dataclass(frozen=True)
class BinanceServerTimeEvidenceV1:
    policy_identity: str
    endpoint: str
    request_started_at: DomainTime
    received_at: DomainTime
    server_time: DomainTime
    raw_payload: bytes
    payload_sha256: str

    @cached_property
    def identity(self) -> str:
        return content_identity(
            "binance-server-time-evidence/v1",
            {
                "policy_identity": self.policy_identity,
                "endpoint": self.endpoint,
                "request_started_at": self.request_started_at,
                "received_at": self.received_at,
                "server_time": self.server_time,
                "payload_sha256": self.payload_sha256,
            },
        )

    @property
    def measured_clock_skew(self) -> timedelta:
        midpoint = (
            self.request_started_at.value
            + (self.received_at.value - self.request_started_at.value) / 2
        )
        return abs(self.server_time.value - midpoint)

    def is_fresh_at(
        self, decision_time: DomainTime, *, policy: BinanceSafetySourcePolicyV1
    ) -> bool:
        return (
            policy.identity == self.policy_identity
            and self.received_at.value <= decision_time.value
            and decision_time.value - self.received_at.value <= policy.max_observation_age
        )


@dataclass(frozen=True)
class BinanceExchangeInfoEvidenceV1:
    policy_identity: str
    endpoint: str
    symbol: str
    received_at: DomainTime
    raw_payload: bytes
    payload_sha256: str
    symbol_status: str
    base_asset: str
    quote_asset: str
    filter_types: tuple[str, ...]

    @cached_property
    def identity(self) -> str:
        return content_identity(
            "binance-exchange-info-evidence/v1",
            {
                "policy_identity": self.policy_identity,
                "endpoint": self.endpoint,
                "symbol": self.symbol,
                "received_at": self.received_at,
                "payload_sha256": self.payload_sha256,
                "symbol_status": self.symbol_status,
                "base_asset": self.base_asset,
                "quote_asset": self.quote_asset,
                "filter_types": self.filter_types,
            },
        )

    def is_fresh_at(
        self, decision_time: DomainTime, *, policy: BinanceSafetySourcePolicyV1
    ) -> bool:
        return (
            policy.identity == self.policy_identity
            and self.received_at.value <= decision_time.value
            and decision_time.value - self.received_at.value <= policy.max_observation_age
        )


class BinanceSafetySourceCollector:
    def __init__(
        self,
        *,
        transport: BinanceSafetyRestTransport,
        policy: BinanceSafetySourcePolicyV1,
        clock: Callable[[], DomainTime] | None = None,
        clock_uncertainty: timedelta | None = None,
    ) -> None:
        self._transport = transport
        self.policy = policy
        self._clock = clock or _utc_now
        self._clock_uncertainty = clock_uncertainty

    def collect_server_time(self) -> BinanceServerTimeEvidenceV1:
        result = self.sample_server_time()
        bound = result.measured_clock_skew
        if self._clock_uncertainty is not None:
            bound += self._clock_uncertainty + (
                result.received_at.value - result.request_started_at.value
            ) / 2
        if bound > self.policy.max_clock_skew:
            raise BinancePublicProtocolError("Binance server time exceeds the declared skew policy")
        return result

    def sample_server_time(self) -> BinanceServerTimeEvidenceV1:
        """Read a raw clock calibration sample before a corrected clock exists."""
        request_started_at = self._clock()
        response = self._get(_TIME_PATH)
        received_at = self._clock()
        if received_at.value < request_started_at.value:
            raise BinancePublicProtocolError("clock regressed during server time request")
        payload = _decode_object(response.body)
        value = payload.get("serverTime")
        if type(value) is not int or value <= 0:
            raise BinancePublicProtocolError("serverTime must be a positive JSON integer")
        try:
            server_time = DomainTime(_EPOCH + timedelta(milliseconds=value))
        except OverflowError as exc:
            raise BinancePublicProtocolError("serverTime is outside the supported range") from exc
        result = BinanceServerTimeEvidenceV1(
            self.policy.identity,
            BINANCE_PUBLIC_SERVER_TIME_ENDPOINT,
            request_started_at,
            received_at,
            server_time,
            response.body,
            hashlib.sha256(response.body).hexdigest(),
        )
        return result

    def collect_exchange_info(self, *, symbol: str) -> BinanceExchangeInfoEvidenceV1:
        if not re.fullmatch(r"[A-Z0-9]{1,20}", symbol):
            raise ValueError("symbol must be uppercase Binance Spot symbol")
        request_started_at = self._clock()
        response = self._get(f"{_EXCHANGE_INFO_PATH}?symbol={symbol}")
        received_at = self._clock()
        if received_at.value < request_started_at.value:
            raise BinancePublicProtocolError("clock regressed during exchangeInfo request")
        payload = _decode_object(response.body)
        entries = payload.get("symbols")
        if not isinstance(entries, list):
            raise BinancePublicProtocolError("exchangeInfo symbols must be an array")
        matches = [
            entry for entry in entries if isinstance(entry, dict) and entry.get("symbol") == symbol
        ]
        if len(matches) != 1:
            raise BinancePublicProtocolError(
                "exchangeInfo must contain exactly one requested symbol"
            )
        entry = matches[0]
        status, base, quote, filters = (
            entry.get("status"),
            entry.get("baseAsset"),
            entry.get("quoteAsset"),
            entry.get("filters"),
        )
        if (
            not isinstance(status, str)
            or not status
            or not isinstance(base, str)
            or not base
            or not isinstance(quote, str)
            or not quote
            or base == quote
        ):
            raise BinancePublicProtocolError("exchangeInfo symbol asset/status metadata is invalid")
        if (
            not isinstance(filters, list)
            or not filters
            or not all(isinstance(item, dict) for item in filters)
        ):
            raise BinancePublicProtocolError("exchangeInfo symbol filters are missing or malformed")
        filter_types = tuple(item.get("filterType") for item in filters)
        if any(not isinstance(item, str) or not item for item in filter_types) or len(
            set(filter_types)
        ) != len(filter_types):
            raise BinancePublicProtocolError(
                "exchangeInfo filter types must be unique non-empty strings"
            )
        return BinanceExchangeInfoEvidenceV1(
            self.policy.identity,
            BINANCE_PUBLIC_REST_ENDPOINT + f"{_EXCHANGE_INFO_PATH}?symbol={symbol}",
            symbol,
            received_at,
            response.body,
            hashlib.sha256(response.body).hexdigest(),
            status,
            base,
            quote,
            filter_types,
        )

    def _get(self, path: str) -> BinanceHttpResponse:
        response = self._transport.get(
            path=path,
            timeout_seconds=self.policy.timeout_seconds,
            max_response_bytes=self.policy.max_response_bytes,
        )
        if response.status_code != 200:
            raise BinancePublicTransportError(
                f"public Binance safety endpoint returned HTTP {response.status_code}",
                status_code=response.status_code,
            )
        if len(response.body) > self.policy.max_response_bytes:
            raise BinancePublicProtocolError(
                "public Binance safety response exceeded the declared byte limit"
            )
        if not response.body:
            raise BinancePublicProtocolError("public Binance safety response is empty")
        return response


def _decode_object(raw: bytes) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise BinancePublicProtocolError(f"duplicate JSON key {key!r}")
            value[key] = item
        return value

    try:
        decoded = json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=unique)
    except BinancePublicProtocolError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise BinancePublicProtocolError("malformed Binance safety JSON") from exc
    if not isinstance(decoded, dict):
        raise BinancePublicProtocolError("Binance safety response must be a JSON object")
    return decoded


def _utc_now() -> DomainTime:
    return DomainTime(datetime.now(timezone.utc))
